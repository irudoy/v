"""Nissan NCS / KWP2000 diagnostic & fast-poll protocol over ISO-TP CAN."""

from __future__ import annotations

import contextlib
import struct
import sys
import time
from typing import TYPE_CHECKING

from nulz.protocols.uds import (  # ty: ignore[import-not-found]
    UDS_DDDI_DEFAULT_ID,
    UDS_DEFAULT_RX_ID,
    UDS_DEFAULT_TX_ID,
    UDS_STANDARD_INFO_DIDS,
    UdsDidSpec,
    UdsProtocol,
    UdsSession,
)
from nulz.sdk import (  # ty: ignore[import-not-found]
    DtcEntry,
    EcuInfo,
    NegativeResponseError,
    ProtocolCapabilities,
    ProtocolError,
    TransportConnection,
    decode_j2012_dtc,
)
from nulz.transport.isotp import IsoTpTimeoutError  # ty: ignore[import-not-found]

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


def _opt_int(options: Mapping[str, object], key: str, default: int) -> int:
    val = options.get(key, default)
    if isinstance(val, (int, float, str)) and not isinstance(val, bool):
        return int(val)
    return int(default)


def _opt_float(options: Mapping[str, object], key: str, default: float) -> float:
    val = options.get(key, default)
    if isinstance(val, (int, float, str)) and not isinstance(val, bool):
        return float(val)
    return float(default)


_NULZ_ENV_REFS = (
    sys.modules.get("nulz.sdk"),
    sys.modules.get("nulz.protocols.uds"),
    sys.modules.get("nulz.transport.isotp"),
)

NISSAN_NCS_PROTOCOL_ID = "nissan_ncs"

NISSAN_NCS_SESSION_DEFAULT = 0x81
NISSAN_NCS_SESSION_EXTENDED = 0xC0
NISSAN_NCS_SESSION_ENGINEERING = 0xFB
NISSAN_DYNAMIC_LID = 0x81
NISSAN_DYNAMIC_LID_MAX_BYTES = 62
NISSAN_DYNAMIC_TXM_SINGLE = 0x04
NISSAN_DYNAMIC_TXM_CONTINUOUS = 0x06
NISSAN_WORK_SUPPORT_APPLY = 0x00
NISSAN_WORK_SUPPORT_STORE = 0x55
NISSAN_WORK_SUPPORT_FINISH = 0xFF


def _clean_ascii(raw: bytes) -> str:
    return bytes(b for b in raw if 0x20 <= b <= 0x7E).decode("ascii", errors="ignore").strip()


_KWP_STORAGE_LABELS: dict[int, str] = {
    0x03: "active",
    0x02: "confirmed",
    0x01: "pending",
}


def _decode_kwp_dtc_status_label(status_byte: int) -> str:
    """Decode ISO 14230-3 KWP2000 statusOfDTC (with UDS low-bit fallback)."""
    st = int(status_byte) & 0xFF
    storage = (st >> 5) & 0x03
    if storage == 0x03:
        return "active"
    if storage == 0x02 or (st & 0x80):
        return "confirmed"
    if storage in _KWP_STORAGE_LABELS:
        return _KWP_STORAGE_LABELS[storage]
    for mask, label in ((0x08, "confirmed"), (0x04, "pending"), (0x01, "active")):
        if st & mask:
            return label
    return "stored"


def decode_kwp_dtc_records(body: bytes) -> list[DtcEntry]:
    if not body:
        return []
    count = min(body[0], len(body[1:]) // 3)
    records = body[1:]
    out: list[DtcEntry] = []
    for idx in range(count):
        off = idx * 3
        raw16 = (records[off] << 8) | records[off + 1]
        code = decode_j2012_dtc(raw16)
        if code is None:
            continue
        st = records[off + 2]
        out.append(
            DtcEntry(
                code=code,
                raw_code=raw16,
                status=_decode_kwp_dtc_status_label(st),
                status_byte=st,
            )
        )
    return out


NISSAN_NCS_STANDARD_DIDS: tuple[UdsDidSpec, ...] = (
    UdsDidSpec(
        "rpm",
        "Engine Speed",
        "Nissan NCS / Engine",
        "RPM",
        0,
        did=0x1201,
        length=2,
        scale=12.5,
        logparam="P8",
    ),
    UdsDidSpec(
        "coolant",
        "Coolant Temperature",
        "Nissan NCS / Temperatures",
        "degC",
        1,
        did=0x1101,
        length=1,
        scale=1.0,
        offset=-50.0,
        logparam="P2",
    ),
    UdsDidSpec(
        "vss",
        "Vehicle Speed",
        "Nissan NCS / Vehicle",
        "km/h",
        1,
        did=0x1102,
        length=1,
        scale=2.0,
        logparam="P9",
    ),
    UdsDidSpec(
        "battery_voltage",
        "Battery Voltage",
        "Nissan NCS / Electrical",
        "V",
        2,
        did=0x1103,
        length=1,
        scale=0.08,
        logparam="P17",
    ),
    UdsDidSpec(
        "iat",
        "Intake Air Temperature",
        "Nissan NCS / Temperatures",
        "degC",
        1,
        did=0x1106,
        length=1,
        scale=1.0,
        offset=-50.0,
        logparam="P11",
    ),
    UdsDidSpec(
        "ignition_timing",
        "Ignition Timing",
        "Nissan NCS / Ignition",
        "degBTDC",
        1,
        did=0x110A,
        length=1,
        decoder=lambda b: 110.0 - float(b[0]),
        logparam="P10",
    ),
    UdsDidSpec(
        "stft_b1",
        "STFT Bank 1",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1123,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P3",
    ),
    UdsDidSpec(
        "stft_b2",
        "STFT Bank 2",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1124,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P5",
    ),
    UdsDidSpec(
        "ltft_b1",
        "LTFT Bank 1",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1125,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P4",
    ),
    UdsDidSpec(
        "ltft_b2",
        "LTFT Bank 2",
        "Nissan NCS / Fuel",
        "%",
        1,
        did=0x1126,
        length=1,
        scale=1.0,
        offset=-100.0,
        logparam="P6",
    ),
    UdsDidSpec(
        "exhaust_cvtc_b1",
        "Exhaust CVTC B1",
        "Nissan NCS / Valve Timing",
        "degCA",
        1,
        did=0x1164,
        length=1,
        scale=0.5,
        offset=-64.0,
    ),
    UdsDidSpec(
        "exhaust_cvtc_b2",
        "Exhaust CVTC B2",
        "Nissan NCS / Valve Timing",
        "degCA",
        1,
        did=0x1165,
        length=1,
        scale=0.5,
        offset=-64.0,
    ),
    UdsDidSpec(
        "exhaust_cvtc_target",
        "Exhaust CVTC Target",
        "Nissan NCS / Valve Timing",
        "degCA",
        1,
        did=0x1166,
        length=1,
        scale=0.5,
        offset=-64.0,
    ),
    UdsDidSpec(
        "maf_total",
        "Mass Air Flow",
        "Nissan NCS / Airflow",
        "g/s",
        2,
        did=0x1209,
        length=2,
        scale=0.01,
        logparam="P12",
    ),
    UdsDidSpec(
        "exhaust_vtc_duty_b1",
        "Exhaust VTC Duty B1",
        "Nissan NCS / Valve Timing",
        "%",
        1,
        did=0x122F,
        length=2,
        scale=100.0 / 1024.0,
    ),
    UdsDidSpec(
        "exhaust_vtc_duty_b2",
        "Exhaust VTC Duty B2",
        "Nissan NCS / Valve Timing",
        "%",
        1,
        did=0x1230,
        length=2,
        scale=100.0 / 1024.0,
    ),
)


class NissanNcsSession(UdsSession):
    """Nissan NCS / KWP2000 diagnostic & fast-poll session built on ``UdsSession``."""

    protocol_id = NISSAN_NCS_PROTOCOL_ID

    def __init__(  # noqa: PLR0913
        self,
        connection: TransportConnection,
        *,
        tx_id: int = UDS_DEFAULT_TX_ID,
        rx_id: int = UDS_DEFAULT_RX_ID,
        is_extended_id: bool = False,
        use_hardware_isotp: bool | None = None,
        dids: Sequence[UdsDidSpec] = (),
        dddi_id: int = UDS_DDDI_DEFAULT_ID,
        fast_poll_mode: str = "auto",
        tester_present_interval_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        eff_dids = tuple(dids) if dids else NISSAN_NCS_STANDARD_DIDS
        super().__init__(
            connection,
            tx_id=tx_id,
            rx_id=rx_id,
            is_extended_id=is_extended_id,
            use_hardware_isotp=use_hardware_isotp,
            dids=eff_dids,
            dddi_id=dddi_id,
            fast_poll_mode=fast_poll_mode,
            tester_present_interval_s=tester_present_interval_s,
            clock=clock,
            sleep=sleep,
        )
        self.protocol_id = NISSAN_NCS_PROTOCOL_ID
        self._active_session = NISSAN_NCS_SESSION_DEFAULT
        self._nissan_lid_configured_sig: tuple[tuple[str, int | None, int | None, int], ...] = ()
        self._nissan_lid_supported: bool | None = None
        # Re-index parameters under "ncs:" prefix.
        self._specs_by_key = {}
        for spec in eff_dids:
            param = spec.to_parameter(prefix="ncs")
            self._specs_by_key[param.key] = (spec, param)

    def close(self) -> None:
        with self._lock:
            was_extended = (
                self.is_open
                and self._active_session not in (0x01, NISSAN_NCS_SESSION_DEFAULT)
                and getattr(self.connection, "is_open", False)
                and not getattr(self.connection.config, "listen_only", True)
            )
            if was_extended:
                with contextlib.suppress(Exception):
                    self.uds_request(0x10, bytes((NISSAN_NCS_SESSION_DEFAULT,)), timeout_s=0.25)
            self._nissan_lid_configured_sig = ()
            self._nissan_lid_supported = None
            super().close()
            self._active_session = NISSAN_NCS_SESSION_DEFAULT

    def start_diagnostic_session(
        self,
        session_type: int | None = None,
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        sess = NISSAN_NCS_SESSION_EXTENDED if session_type is None else int(session_type)
        body = super().start_diagnostic_session(sess, timeout_s=timeout_s)
        self._nissan_lid_configured_sig = ()
        self._nissan_lid_supported = None
        return bytes(body)

    def tester_present(
        self,
        *,
        suppress_response: bool = False,
        timeout_s: float = 0.5,
    ) -> None:
        with self._lock:
            sub = 0x02 if suppress_response else 0x01
            if suppress_response:
                self._client.send_only(bytes([0x3E, sub]))
            else:
                self.uds_request(0x3E, bytes([sub]), timeout_s=timeout_s)
            self._last_tester_present_at = self._clock()

    def maybe_send_tester_present(self, *, timeout_s: float = 0.5) -> bool:
        with self._lock:
            if self._active_session in (0x01, NISSAN_NCS_SESSION_DEFAULT):
                return False
            now = self._clock()
            if (
                self._last_tester_present_at is not None
                and (now - self._last_tester_present_at) < self.tester_present_interval_s
            ):
                return False
            self.tester_present(suppress_response=False, timeout_s=timeout_s)
            return True

    def read_data_by_local_identifier(
        self,
        lid: int,
        params: bytes = b"",
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        with self._lock:
            lid_byte = int(lid)
            if not (0 <= lid_byte <= 0xFF):
                raise ProtocolError(f"LID out of range (0..0xFF): {lid}")
            body = self.uds_request(0x21, bytes([lid_byte]) + bytes(params), timeout_s=timeout_s)
            if not body or body[0] != lid_byte:
                raise ProtocolError(
                    f"unexpected 0x21 response for LID 0x{lid_byte:02X}: {body.hex(' ')}"
                )
            return bytes(body[1:])

    def read_memory_by_address(  # noqa: PLR0913
        self,
        address: int,
        size: int,
        *,
        addr_bytes: int = 4,
        size_bytes: int | None = None,
        use_alfid: bool = False,
        timeout_s: float = 1.0,
    ) -> bytes:
        if use_alfid:
            return bytes(
                super().read_memory_by_address(
                    address,
                    size,
                    addr_bytes=addr_bytes,
                    size_bytes=1 if size_bytes is None else size_bytes,
                    timeout_s=timeout_s,
                )
            )
        with self._lock:
            eff_size_bytes = 2 if size_bytes is None else int(size_bytes)
            addr_i = int(address)
            size_i = int(size)
            if not (1 <= addr_bytes <= 4) or not (1 <= eff_size_bytes <= 4):
                raise ProtocolError("addr_bytes and size_bytes must be in 1..4")
            req = addr_i.to_bytes(addr_bytes, "big") + size_i.to_bytes(eff_size_bytes, "big")
            return bytes(self.uds_request(0x23, req, timeout_s=timeout_s))

    def nissan_define_dynamic_lid(
        self,
        addresses: Sequence[int],
        *,
        lid: int = NISSAN_DYNAMIC_LID,
        timeout_s: float = 1.0,
    ) -> None:
        with self._lock:
            if not addresses:
                raise ProtocolError("nissan_define_dynamic_lid requires at least one byte address")
            if len(addresses) > NISSAN_DYNAMIC_LID_MAX_BYTES:
                raise ProtocolError(
                    f"Nissan dynamic LID supports at most {NISSAN_DYNAMIC_LID_MAX_BYTES} bytes"
                )
            lid_byte = int(lid) & 0xFF
            req = bytearray([lid_byte])
            for addr in addresses:
                req.append(0x83)
                req.extend(struct.pack(">I", int(addr)))
            self._nissan_lid_configured_sig = ()
            body = self.uds_request(0xAC, bytes(req), timeout_s=timeout_s)
            if not body or body[0] != lid_byte:
                raise ProtocolError(f"unexpected 0xAC response: {body.hex(' ')}")

    def nissan_read_dynamic_lid(
        self,
        *,
        lid: int = NISSAN_DYNAMIC_LID,
        txm: int = NISSAN_DYNAMIC_TXM_SINGLE,
        nrs: int = 1,
        timeout_s: float = 1.0,
    ) -> bytes:
        return self.read_data_by_local_identifier(
            lid, bytes([int(txm) & 0xFF, int(nrs) & 0xFF]), timeout_s=timeout_s
        )

    def nissan_io_control(
        self,
        lid: int,
        control_option: int,
        state: bytes = b"",
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        with self._lock:
            if getattr(self.connection.config, "listen_only", False):
                raise ProtocolError("cannot run Active Test (0x30) in listen-only mode")
            req = bytes([int(lid) & 0xFF, int(control_option) & 0xFF]) + bytes(state)
            return bytes(self.uds_request(0x30, req, timeout_s=timeout_s))

    def nissan_work_support(
        self,
        lid: int,
        value: int = 0,
        control: int = NISSAN_WORK_SUPPORT_APPLY,
        *,
        timeout_s: float = 1.0,
    ) -> bytes:
        with self._lock:
            if getattr(self.connection.config, "listen_only", False):
                raise ProtocolError("cannot access Work Support (0x3B) in listen-only mode")
            lid_byte = int(lid) & 0xFF
            if lid_byte == 0x00:
                body = self.uds_request(0x3B, b"\x00", timeout_s=timeout_s)
                if not body or body[0] != 0x00:
                    raise ProtocolError(f"unexpected 0x3B 0x00 response: {body.hex(' ')}")
                return bytes(body[1:])
            ctrl_byte = int(control)
            if ctrl_byte not in (
                NISSAN_WORK_SUPPORT_APPLY,
                NISSAN_WORK_SUPPORT_STORE,
                NISSAN_WORK_SUPPORT_FINISH,
            ):
                raise ProtocolError(f"invalid Work Support control byte 0x{ctrl_byte:X}")
            body = self.uds_request(
                0x3B, bytes([lid_byte, int(value) & 0xFF, ctrl_byte]), timeout_s=timeout_s
            )
            if not body or body[0] != lid_byte:
                raise ProtocolError(f"unexpected 0x3B response for LID 0x{lid_byte:02X}")
            return bytes(body[1:])

    def _enter_after_sales_session_best_effort(self, *, timeout_s: float = 1.0) -> None:
        if self._active_session not in (0x01, NISSAN_NCS_SESSION_DEFAULT):
            return
        # Module stays in default session when 0x10 0xC0 is not supported/needed.
        with contextlib.suppress(NegativeResponseError):
            self.start_diagnostic_session(NISSAN_NCS_SESSION_EXTENDED, timeout_s=timeout_s)

    @staticmethod
    def _decode_kwp_dtc_records(body: bytes) -> list[DtcEntry]:
        return decode_kwp_dtc_records(body)

    def _is_listen_only(self) -> bool:
        cfg = getattr(self.connection, "config", None)
        return True if cfg is None else bool(getattr(cfg, "listen_only", True))

    def read_dtcs(
        self,
        *,
        status_mask: int = 0xFF,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 1.0,
    ) -> list[DtcEntry]:
        with self._lock:
            if self._is_listen_only():
                raise ProtocolError("cannot read DTCs in listen-only mode")
            self._enter_after_sales_session_best_effort(timeout_s=timeout_s)
            group_bytes = (int(group_of_dtc) & 0xFFFF).to_bytes(2, "big")
            fallback_nrcs = (0x11, 0x12, 0x13, 0x31, 0x7E, 0x7F)
            try:
                body = self.uds_request(0x17, group_bytes, timeout_s=timeout_s)
                return self._decode_kwp_dtc_records(body)
            except NegativeResponseError as exc:
                if exc.nrc not in fallback_nrcs:
                    raise
            for mask in (0x00, 0x02):
                try:
                    body = self.uds_request(0x18, bytes((mask,)) + group_bytes, timeout_s=timeout_s)
                    return self._decode_kwp_dtc_records(body)
                except NegativeResponseError as exc:
                    if exc.nrc in (0x11, 0x7F):
                        break
                    if exc.nrc not in fallback_nrcs:
                        raise
                    if exc.nrc != 0x12:
                        break
            return super().read_dtcs(status_mask=status_mask, timeout_s=timeout_s)

    def _clear_dtcs_via_engineering_session(
        self,
        req: bytes,
        *,
        timeout_s: float,
        original_exc: NegativeResponseError,
    ) -> bool:
        prev_session = self._active_session
        try:
            self.start_diagnostic_session(
                NISSAN_NCS_SESSION_ENGINEERING,
                timeout_s=min(timeout_s, 1.0),
            )
        except (NegativeResponseError, ProtocolError, IsoTpTimeoutError):
            raise original_exc from None
        try:
            self.uds_request(0x14, req, timeout_s=timeout_s)
        finally:
            if prev_session != NISSAN_NCS_SESSION_ENGINEERING:
                with contextlib.suppress(Exception):
                    self.start_diagnostic_session(
                        prev_session,
                        timeout_s=min(timeout_s, 0.5),
                    )
        return True

    def clear_dtcs(
        self,
        *,
        group_of_dtc: int = 0xFF00,
        timeout_s: float = 2.0,
    ) -> bool:
        with self._lock:
            if self._is_listen_only():
                raise ProtocolError("cannot clear DTCs in listen-only mode")
            self._enter_after_sales_session_best_effort(timeout_s=min(timeout_s, 1.0))
            grp = int(group_of_dtc)
            req = grp.to_bytes(2 if grp <= 0xFFFF else 3, "big")
            try:
                self.uds_request(0x14, req, timeout_s=timeout_s)
            except NegativeResponseError as exc:
                if grp <= 0xFFFF and exc.nrc in (0x13, 0x31):
                    self.uds_request(0x14, b"\xff\xff\xff", timeout_s=timeout_s)
                    return True
                # Hitachi SH7058/SH7059 ECM gates SID 0x14 in session 0xC0 behind NATS
                # authorization (returning NRC 0x22 on a bench without BCM/key), while
                # allowing the exact same 0x14 FF 00 clear in engineering session 0x10 0xFB.
                # Restore the previous session afterward because SID 0x17/0x22/0x30/0x3B
                # are only permitted in 0xC0 (flags 0x0100 in CAN App service table).
                if exc.nrc == 0x22 and self._active_session != NISSAN_NCS_SESSION_ENGINEERING:
                    return self._clear_dtcs_via_engineering_session(
                        req,
                        timeout_s=timeout_s,
                        original_exc=exc,
                    )
                raise
            else:
                return True

    def _read_standard_info_dids(
        self,
        *,
        part_number: str,
        timeout_s: float,
    ) -> tuple[bool, str, str, str, dict[str, str]]:
        saw_reply = False
        vin = ""
        cal_id = ""
        extra: dict[str, str] = {}
        for field_name, did in UDS_STANDARD_INFO_DIDS.items():
            try:
                body = self.read_data_by_identifier([did], timeout_s=timeout_s)
            except (NegativeResponseError, ProtocolError):
                continue
            saw_reply = True
            if len(body) < 2 or struct.unpack(">H", body[:2])[0] != did:
                continue
            val = _clean_ascii(body[2:])
            if not val:
                continue
            if field_name == "vin":
                vin = val[:17]
            elif field_name == "cal_id":
                cal_id = val
            elif field_name == "part_number" and not part_number:
                part_number = val
            else:
                extra[field_name] = val
        return saw_reply, vin, cal_id, part_number, extra

    def read_ecu_info(self, *, timeout_s: float = 1.0) -> EcuInfo:
        with self._lock:
            part_number = ""
            ecu_id = ""
            saw_reply = False
            try:
                raw_id = self.read_data_by_local_identifier(0x10, timeout_s=timeout_s)
                saw_reply = True
                part_number = _clean_ascii(raw_id) or raw_id.hex().upper()
                ecu_id = part_number
            except NegativeResponseError:
                saw_reply = True
            except ProtocolError as exc:
                if not isinstance(exc.__cause__, IsoTpTimeoutError):
                    raise
            did_reply, vin, cal_id, part_number, extra = self._read_standard_info_dids(
                part_number=part_number,
                timeout_s=timeout_s,
            )
            saw_reply = saw_reply or did_reply
            if not saw_reply and not (vin or cal_id or ecu_id or part_number):
                return EcuInfo(protocol_id=self.protocol_id)
            return EcuInfo(
                protocol_id=self.protocol_id,
                vin=vin,
                cal_id=cal_id,
                ecu_id=ecu_id,
                part_number=part_number,
                extra=extra,
            )


class NissanNcsProtocol(UdsProtocol):
    """ProtocolProvider for Nissan NCS / KWP2000 over ISO-TP CAN."""

    protocol_id = NISSAN_NCS_PROTOCOL_ID
    display_name = "Nissan NCS / KWP2000 (0x10 0xC0 / 0x22 / 0x21 / 0xAC)"
    capabilities = ProtocolCapabilities(
        live_polling=True,
        fast_poll=True,
        read_dtc=True,
        clear_dtc=True,
        read_ecu_info=True,
        read_memory=True,
        active_tests=True,
        work_support=True,
        supported_transports=("can", "iso15765"),
    )

    def create_session(
        self,
        connection: TransportConnection,
        **options: object,
    ) -> NissanNcsSession:
        raw_use_hw = options.get("use_hardware_isotp")
        use_hw = raw_use_hw if isinstance(raw_use_hw, bool) else None
        raw_dids = options.get("dids", ())
        dids: tuple[UdsDidSpec, ...] = (
            tuple(raw_dids) if isinstance(raw_dids, (tuple, list)) else ()
        )
        return NissanNcsSession(
            connection,
            tx_id=_opt_int(options, "tx_id", UDS_DEFAULT_TX_ID),
            rx_id=_opt_int(options, "rx_id", UDS_DEFAULT_RX_ID),
            is_extended_id=bool(options.get("is_extended_id", False)),
            use_hardware_isotp=use_hw,
            dids=dids,
            dddi_id=_opt_int(options, "dddi_id", UDS_DDDI_DEFAULT_ID),
            fast_poll_mode=str(options.get("fast_poll_mode", "auto")),
            tester_present_interval_s=_opt_float(options, "tester_present_interval_s", 2.0),
        )
