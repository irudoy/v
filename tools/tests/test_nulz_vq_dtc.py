"""Offline tests for VQ HR DTC protocols (Nissan NCS CAN + RE5R05A TCM K-Line) and diagnostics targets."""

from __future__ import annotations

import importlib
import sys
import types
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest


def _install_nulz_diag_stubs(monkeypatch: pytest.MonkeyPatch):
    """Install lightweight nulz.sdk + nulz.protocols.uds stubs when nulz is not installed."""
    nulz_pkg = types.ModuleType("nulz")
    sdk_mod = types.ModuleType("nulz.sdk")
    proto_pkg = types.ModuleType("nulz.protocols")
    uds_mod = types.ModuleType("nulz.protocols.uds")
    transport_pkg = types.ModuleType("nulz.transport")
    isotp_mod = types.ModuleType("nulz.transport.isotp")

    class ProtocolError(RuntimeError):
        pass

    class NegativeResponseError(ProtocolError):
        def __init__(self, sid: int, nrc: int) -> None:
            super().__init__(f"NRC 0x{nrc:02X} for SID 0x{sid:02X}")
            self.sid = sid
            self.nrc = nrc

    class IsoTpTimeoutError(TimeoutError):
        pass

    @dataclass(frozen=True)
    class DtcEntry:
        code: str
        raw_code: int
        status: str = "confirmed"
        status_byte: int = 0
        description: str = ""

    @dataclass(frozen=True)
    class EcuInfo:
        protocol_id: str
        vin: str = ""
        cal_id: str = ""
        ecu_id: str = ""
        part_number: str = ""
        extra: dict[str, str] = field(default_factory=dict)

    @dataclass(frozen=True)
    class ProtocolCapabilities:
        live_polling: bool = False
        fast_poll: bool = False
        read_dtc: bool = False
        clear_dtc: bool = False
        read_ecu_info: bool = False
        read_memory: bool = False
        active_tests: bool = False
        work_support: bool = False
        supported_transports: tuple[str, ...] = ()

    @dataclass(frozen=True)
    class ProtocolParameter:
        key: str
        label: str = ""

    @dataclass(frozen=True)
    class ProtocolSample:
        protocol_id: str
        timestamp: float
        values: dict[str, float]
        logparam_values: dict[str, float] = field(default_factory=dict)

    @dataclass(frozen=True)
    class DiagnosticTargetSpec:
        target_id: str
        name: str
        protocol_id: str
        transport_hint: str = "can"
        protocol_options: Mapping[str, Any] = field(default_factory=dict)
        supports_clear: bool = True
        supports_freeze_frame: bool = False
        description: str = ""
        order: int = 100

    class DiagnosticsExtensionProvider:
        provider_id: str = ""
        display_name: str = ""

        def dtc_descriptions(self) -> Mapping[str, str]:
            return {}

        def diagnostic_targets(self):
            return ()

    class ProtocolSession:
        protocol_id: str = ""

        def __init__(self, connection: Any) -> None:
            self.connection = connection
            self._open = False

        @property
        def is_open(self) -> bool:
            return self._open

        def open(self) -> None:
            self._open = True

        def close(self) -> None:
            self._open = False

        def __enter__(self):
            self.open()
            return self

        def __exit__(self, *_exc) -> None:
            self.close()

    class ProtocolProvider:
        protocol_id: str = ""
        display_name: str = ""
        capabilities = ProtocolCapabilities()

    class CanFrameDecoderProvider:
        pass

    @dataclass(frozen=True)
    class FlashCapabilities:
        supports_read: bool = True
        supports_verify: bool = True
        supports_write: bool = True
        supports_block_write: bool = True
        supports_recovery: bool = True
        write_hardware_qualified: bool = True
        read_only_default: bool = False
        supported_transports: tuple[str, ...] = ()
        expected_rom_sizes: tuple[int, ...] = ()
        block_size: int = 0x1000
        erase_blocks: tuple[tuple[int, int], ...] = ()
        protected_prefix_bytes: int = 0
        protected_region_label: str = ""
        cal_region_range: tuple[int, int] | None = None
        ecu_part_prefixes: tuple[str, ...] = ()
        self_verifying_write: bool = False
        supports_eeprom: bool = False
        eeprom_size: int = 0
        eeprom_description: str = ""
        supports_reboot: bool = False
        notes: str = ""

    @dataclass(frozen=True)
    class FlashResult:
        ok: bool
        bytes_transferred: int = 0
        sha256: str = ""
        detail: str = ""
        ecu_modified: bool = False

    @dataclass(frozen=True)
    class FlashEcuIdentity:
        ecu_id: str = ""
        rom_id: str = ""

    class FlashProvider:
        pass

    def decode_j2012_dtc(raw_u16: int) -> str | None:
        raw = int(raw_u16) & 0xFFFF
        if raw == 0:
            return None
        prefix = ("P", "C", "B", "U")[(raw >> 14) & 0x3]
        return f"{prefix}{(raw >> 12) & 0x3:X}{(raw >> 8) & 0xF:X}{(raw >> 4) & 0xF:X}{raw & 0xF:X}"

    class UdsDidSpec:
        def __init__(self, key: str, label: str = "", *args: Any, **kwargs: Any) -> None:
            del args, kwargs
            self.key = key
            self.label = label

        def to_parameter(self, prefix: str = "uds") -> ProtocolParameter:
            return ProtocolParameter(key=f"{prefix}:{self.key}", label=self.label)

    class UdsSession(ProtocolSession):
        def __init__(self, connection: Any, **kwargs: Any) -> None:
            super().__init__(connection)
            import threading

            self._lock = threading.RLock()
            self._active_session = 0x01
            self._clock = kwargs.get("clock")
            self._sleep = kwargs.get("sleep")
            self.tester_present_interval_s = float(kwargs.get("tester_present_interval_s", 2.0))
            self._last_tester_present_at = None
            self.uds_calls: list[tuple[int, bytes]] = []
            self._uds_handler = getattr(connection, "uds_handler", None)

        def start_diagnostic_session(self, session_type: int, *, timeout_s: float = 1.0) -> bytes:
            body = self.uds_request(0x10, bytes((int(session_type) & 0xFF,)), timeout_s=timeout_s)
            self._active_session = int(session_type) & 0xFF
            return body

        def uds_request(self, sid: int, data: bytes = b"", *, timeout_s: float = 1.0) -> bytes:
            del timeout_s
            self.uds_calls.append((sid, bytes(data)))
            if self._uds_handler is None:
                raise ProtocolError("no uds_handler attached")
            return self._uds_handler(sid, bytes(data))

        def read_dtcs(self, *, status_mask: int = 0xFF, timeout_s: float = 1.0) -> list[DtcEntry]:
            body = self.uds_request(0x19, bytes((0x02, status_mask & 0xFF)), timeout_s=timeout_s)
            out: list[DtcEntry] = []
            recs = body[2:] if len(body) >= 2 else b""
            for i in range(0, len(recs) - 3, 4):
                raw16 = (recs[i] << 8) | recs[i + 1]
                code = decode_j2012_dtc(raw16)
                if code:
                    out.append(
                        DtcEntry(
                            code=code,
                            raw_code=(raw16 << 8) | recs[i + 2],
                            status="confirmed",
                            status_byte=recs[i + 3],
                        )
                    )
            return out

    class UdsProtocol(ProtocolProvider):
        pass

    sdk_mod.CanFrameDecoderProvider = CanFrameDecoderProvider
    sdk_mod.ChecksumDomainStatus = object
    sdk_mod.ChecksumReport = object
    sdk_mod.DiagnosticTargetSpec = DiagnosticTargetSpec
    sdk_mod.DiagnosticsExtensionProvider = DiagnosticsExtensionProvider
    sdk_mod.DtcEntry = DtcEntry
    sdk_mod.EcuInfo = EcuInfo
    sdk_mod.FlashCapabilities = FlashCapabilities
    sdk_mod.FlashEcuIdentity = FlashEcuIdentity
    sdk_mod.FlashProvider = FlashProvider
    sdk_mod.FlashResult = FlashResult
    sdk_mod.IsoTpRequestClient = object
    sdk_mod.NegativeResponseError = NegativeResponseError
    sdk_mod.ProtocolCapabilities = ProtocolCapabilities
    sdk_mod.ProtocolError = ProtocolError
    sdk_mod.ProtocolParameter = ProtocolParameter
    sdk_mod.ProtocolProvider = ProtocolProvider
    sdk_mod.ProtocolSample = ProtocolSample
    sdk_mod.ProtocolSession = ProtocolSession
    sdk_mod.TransportConfig = object
    sdk_mod.TransportConnection = object
    sdk_mod.TransportError = RuntimeError
    sdk_mod.decode_j2012_dtc = decode_j2012_dtc
    sdk_mod.finite_or_none = lambda v: float(v) if v is not None else None

    uds_mod.UDS_DDDI_DEFAULT_ID = 0xF200
    uds_mod.UDS_DEFAULT_RX_ID = 0x7E8
    uds_mod.UDS_DEFAULT_TX_ID = 0x7E0
    uds_mod.UDS_STANDARD_INFO_DIDS = {}
    uds_mod.UdsDidSpec = UdsDidSpec
    uds_mod.UdsProtocol = UdsProtocol
    uds_mod.UdsSession = UdsSession

    isotp_mod.IsoTpError = RuntimeError
    isotp_mod.IsoTpTimeoutError = IsoTpTimeoutError

    for name, mod in (
        ("nulz", nulz_pkg),
        ("nulz.sdk", sdk_mod),
        ("nulz.protocols", proto_pkg),
        ("nulz.protocols.uds", uds_mod),
        ("nulz.transport", transport_pkg),
        ("nulz.transport.isotp", isotp_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    for mod_name in (
        "tools.nulz_vq_plugin.flashers",
        "tools.nulz_vq_plugin.protocols",
        "tools.nulz_vq_plugin.diagnostics",
    ):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)

    protocols_mod = importlib.import_module("tools.nulz_vq_plugin.protocols")
    diagnostics_mod = importlib.import_module("tools.nulz_vq_plugin.diagnostics")
    flashers_mod = importlib.import_module("tools.nulz_vq_plugin.flashers")
    return protocols_mod, diagnostics_mod, flashers_mod, NegativeResponseError, ProtocolError


class _FakeUdsConnection:
    def __init__(self, handler, *, listen_only: bool = False) -> None:
        self.uds_handler = handler
        self.config = types.SimpleNamespace(listen_only=listen_only)
        self.is_open = True


class _FakeKlineConnection:
    """In-memory ISO 14230 K-Line responder for RE5R05A TCM tests."""

    def __init__(self, handler, *, listen_only: bool = False) -> None:
        self._handler = handler
        self.config = types.SimpleNamespace(listen_only=listen_only)
        self.is_open = True
        self.has_hardware_checksum = False
        self._rx_queue: list[bytes] = []
        self.sent_payloads: list[bytes] = []
        self.fast_init_calls = 0

    def fast_init(self, start_frame: bytes, *, timeout_s: float = 1.5) -> bytes:
        del timeout_s
        self.fast_init_calls += 1
        # Parse payload from KWP2000 frame: [fmt, tgt, src, payload..., csum]
        payload = start_frame[3:-1]
        self.sent_payloads.append(payload)
        resp_payload = self._handler(payload)
        return self._wrap_response(resp_payload)

    def write_bytes(self, frame: bytes) -> None:
        payload = frame[3:-1]
        self.sent_payloads.append(payload)
        resp_payload = self._handler(payload)
        if resp_payload is not None:
            self._rx_queue.append(self._wrap_response(resp_payload))

    def read_kline_message(self, *, timeout_s: float = 1.0) -> bytes:
        del timeout_s
        return self._rx_queue.pop(0) if self._rx_queue else b""

    @staticmethod
    def _wrap_response(payload: bytes) -> bytes:
        hdr = bytes((0x80 | len(payload), 0xF1, 0x18)) + payload
        return hdr + bytes((sum(hdr) & 0xFF,))


def test_nissan_ncs_read_and_clear_dtcs_with_kwp_and_uds_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protocols_mod, _, _, NegativeResponseError, ProtocolError = _install_nulz_diag_stubs(
        monkeypatch
    )

    # 1) Primary Nissan NCS path: 10 C0 -> 17 FF 00 -> P1089 (current) + U1000 (past)
    def _ncs_kwp17(sid: int, data: bytes) -> bytes:
        if sid == 0x10 and data == b"\xc0":
            return b"\xc0"
        if sid == 0x17 and data == b"\xff\x00":
            # count=3: P1089 (0xE0 active), U1000 (0x40 confirmed), P0300 (0x20 pending)
            return bytes((3, 0x10, 0x89, 0xE0, 0xD0, 0x00, 0x40, 0x03, 0x00, 0x20))
        if sid == 0x14 and data == b"\xff\x00":
            return b"\xff\x00"
        raise NegativeResponseError(sid, 0x11)

    sess = protocols_mod.NissanNcsProtocol().create_session(_FakeUdsConnection(_ncs_kwp17))
    with sess:
        dtcs = sess.read_dtcs()
        assert [(d.code, d.status) for d in dtcs] == [
            ("P1089", "active"),
            ("U1000", "confirmed"),
            ("P0300", "pending"),
        ]
        assert (0x10, b"\xc0") in sess.uds_calls
        assert sess.clear_dtcs() is True
    # Closing an extended 0xC0 session restores default session 0x81 best-effort.
    assert (0x10, b"\x81") in sess.uds_calls
    # Direct unit checks for KWP2000 statusOfDTC decoding (bits 7..5 + UDS low-bit fallback).
    decode_st = protocols_mod._decode_kwp_dtc_status_label
    assert decode_st(0xE0) == "active"
    assert decode_st(0x60) == "active"
    assert decode_st(0xC0) == "confirmed"
    assert decode_st(0x40) == "confirmed"
    assert decode_st(0x80) == "confirmed"
    assert decode_st(0x20) == "pending"
    assert decode_st(0x08) == "confirmed"
    assert decode_st(0x04) == "pending"
    assert decode_st(0x01) == "active"
    assert decode_st(0x00) == "stored"

    # 2) Fallback 0x17 NRC 0x13 (incorrectMessageLength) -> 0x18 00 FF 00; Clear 14 FF 00 NRC 0x13 -> 14 FF FF FF
    def _ncs_kwp18(sid: int, data: bytes) -> bytes:
        if sid == 0x10:
            raise NegativeResponseError(sid, 0x12)
        if sid == 0x17:
            raise NegativeResponseError(sid, 0x13)
        if sid == 0x18 and data == b"\x00\xff\x00":
            return bytes((1, 0x51, 0x30, 0xE0))  # C1130
        if sid == 0x14 and data == b"\xff\x00":
            raise NegativeResponseError(sid, 0x13)
        if sid == 0x14 and data == b"\xff\xff\xff":
            return b""
        raise NegativeResponseError(sid, 0x11)

    sess2 = protocols_mod.NissanNcsProtocol().create_session(_FakeUdsConnection(_ncs_kwp18))
    with sess2:
        dtcs2 = sess2.read_dtcs()
        assert [d.code for d in dtcs2] == ["C1130"]
        assert sess2.clear_dtcs() is True
        assert (0x14, b"\xff\xff\xff") in sess2.uds_calls

    # 3) Fallback 0x17 (NRC 0x31) + 0x18 0x00 (NRC 0x12) -> 0x18 0x02 FF 00
    def _ncs_kwp18_mask02(sid: int, data: bytes) -> bytes:
        if sid == 0x10:
            raise NegativeResponseError(sid, 0x12)
        if sid == 0x17:
            raise NegativeResponseError(sid, 0x31)
        if sid == 0x18 and data == b"\x00\xff\x00":
            raise NegativeResponseError(sid, 0x12)
        if sid == 0x18 and data == b"\x02\xff\x00":
            return bytes((1, 0x10, 0x92, 0x60))  # P1092
        raise NegativeResponseError(sid, 0x11)

    sess_m2 = protocols_mod.NissanNcsProtocol().create_session(
        _FakeUdsConnection(_ncs_kwp18_mask02)
    )
    with sess_m2:
        dtcs_m2 = sess_m2.read_dtcs()
        assert [(d.code, d.status) for d in dtcs_m2] == [("P1092", "active")]

    # 4) Fallback 0x17 (NRC 0x31) + 0x18 (NRC 0x11) -> UDS 0x19 0x02 0xFF (no redundant 0x18 0x02)
    def _ncs_uds19(sid: int, data: bytes) -> bytes:
        if sid == 0x17:
            raise NegativeResponseError(sid, 0x31)
        if sid in (0x10, 0x18):
            raise NegativeResponseError(sid, 0x11)
        if sid == 0x19 and data[:1] == b"\x02":
            return bytes((0x02, 0xFF, 0x90, 0x15, 0x00, 0x08))  # B1015
        raise NegativeResponseError(sid, 0x11)

    sess3 = protocols_mod.NissanNcsProtocol().create_session(_FakeUdsConnection(_ncs_uds19))
    with sess3:
        dtcs3 = sess3.read_dtcs()
        assert [d.code for d in dtcs3] == ["B1015"]
        assert (0x18, b"\x02\xff\x00") not in sess3.uds_calls

    # 5) Listen-only must block both read_dtcs and clear_dtcs
    lo_sess = protocols_mod.NissanNcsProtocol().create_session(
        _FakeUdsConnection(_ncs_kwp17, listen_only=True)
    )
    with lo_sess:
        with pytest.raises(ProtocolError, match="listen-only"):
            lo_sess.read_dtcs()
        with pytest.raises(ProtocolError, match="listen-only"):
            lo_sess.clear_dtcs()


def test_nissan_tcm_kline_session_read_clear_and_ecu_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protocols_mod, _, _, _, ProtocolError = _install_nulz_diag_stubs(monkeypatch)

    def _tcm_handler(payload: bytes) -> bytes:
        sid = payload[0]
        if sid == 0x81:
            return bytes((0xC1, 0xEF, 0x8F))
        if sid == 0x10:
            return bytes((0x50, payload[1]))
        if sid == 0x18 and payload == b"\x18\x00\xff\x00":
            # count=2: P1757 (0x1757, confirmed), P1715 (0x1715, pending)
            return bytes((0x58, 2, 0x17, 0x57, 0xE0, 0x17, 0x15, 0x20))
        if sid == 0x14 and payload == b"\x14\xff\x00":
            return b"\x54\xff\x00"
        if sid == 0x1A and payload == b"\x1a\x80":
            return b"\x5a\x8031036-JK00A"
        if sid == 0x1A and payload == b"\x1a\x84":
            return b"\x5a\x84CAL-JK00A"
        if sid == 0x82:
            return b"\xc2"
        return bytes((0x7F, sid, 0x11))

    conn = _FakeKlineConnection(_tcm_handler)
    sess = protocols_mod.NissanTcmKlineProtocol().create_session(conn)
    with sess:
        dtcs = sess.read_dtcs()
        assert [(d.code, d.status) for d in dtcs] == [("P1757", "active"), ("P1715", "pending")]
        sample = sess.poll_once()
        assert sample.protocol_id == protocols_mod.NISSAN_TCM_KLINE_PROTOCOL_ID
        assert sample.values == {}
        info = sess.read_ecu_info()
        assert info.part_number == "31036-JK00A"
        assert info.extra.get("cal_id") == "CAL-JK00A"
        assert sess.clear_dtcs() is True
    assert conn.fast_init_calls == 1
    assert b"\x10\x81" not in conn.sent_payloads
    assert b"\x82" in conn.sent_payloads

    # Fallback 0x18 0x00 (NRC 0x12) -> 0x18 0x02 FF 00
    def _tcm_mask02_handler(payload: bytes) -> bytes:
        sid = payload[0]
        if sid == 0x81:
            return bytes((0xC1, 0xEF, 0x8F))
        if sid == 0x18 and payload == b"\x18\x00\xff\x00":
            return bytes((0x7F, 0x18, 0x12))
        if sid == 0x18 and payload == b"\x18\x02\xff\x00":
            return bytes((0x58, 1, 0x17, 0x52, 0xE0))  # P1752
        if sid == 0x82:
            return b"\xc2"
        return bytes((0x7F, sid, 0x11))

    conn_m2 = _FakeKlineConnection(_tcm_mask02_handler)
    with protocols_mod.NissanTcmKlineProtocol().create_session(conn_m2) as sess_m2:
        assert [d.code for d in sess_m2.read_dtcs()] == ["P1752"]

    # Fallback 0x18 NRC 0x11 -> 0x17 FF 00 and 14 FF 00 NRC 0x13 -> 14 FF FF FF
    def _tcm_fallback_handler(payload: bytes) -> bytes:
        sid = payload[0]
        if sid == 0x81:
            return bytes((0xC1, 0xEF, 0x8F))
        if sid == 0x10:
            return bytes((0x7F, 0x10, 0x11))
        if sid == 0x18:
            return bytes((0x7F, 0x18, 0x11))
        if sid == 0x17 and payload == b"\x17\xff\x00":
            return bytes((0x57, 1, 0xD0, 0x00, 0xE0))  # U1000
        if sid == 0x14 and payload == b"\x14\xff\x00":
            return bytes((0x7F, 0x14, 0x13))
        if sid == 0x14 and payload == b"\x14\xff\xff\xff":
            return b"\x54"
        if sid == 0x82:
            return b"\xc2"
        return bytes((0x7F, sid, 0x11))

    conn2 = _FakeKlineConnection(_tcm_fallback_handler)
    with protocols_mod.NissanTcmKlineProtocol().create_session(conn2) as sess2:
        assert [d.code for d in sess2.read_dtcs()] == ["U1000"]
        assert sess2.clear_dtcs() is True
    # NRC 0x11 on SID 0x18 must fall back straight to 0x17 without retrying 0x18 0x02.
    assert b"\x18\x02\xff\x00" not in conn2.sent_payloads

    # Unreachable TCM must fail fast in read_ecu_info() (single start_communication, not 4x loop).
    silent_conn = _FakeKlineConnection(lambda _p: b"")
    with protocols_mod.NissanTcmKlineProtocol().create_session(
        silent_conn, timeout_s=0.05
    ) as silent_sess:
        silent_sess._idle_before_init_s = 0.0
        with pytest.raises(ProtocolError):
            silent_sess.read_ecu_info(timeout_s=0.05)
    assert silent_conn.fast_init_calls == 2  # 1 start_communication(attempts=2), not 8

    # Listen-only and missing config must fail closed on K-Line reads and clears.
    lo_conn = _FakeKlineConnection(_tcm_handler, listen_only=True)
    with protocols_mod.NissanTcmKlineProtocol().create_session(lo_conn) as lo_sess:
        with pytest.raises(ProtocolError, match="listen-only"):
            lo_sess.read_dtcs()
        with pytest.raises(ProtocolError, match="listen-only"):
            lo_sess.clear_dtcs()
    no_cfg_conn = _FakeKlineConnection(_tcm_handler)
    no_cfg_conn.config = None
    with protocols_mod.NissanTcmKlineProtocol().create_session(no_cfg_conn) as no_cfg_sess:
        with pytest.raises(ProtocolError, match="listen-only"):
            no_cfg_sess.read_dtcs()


def test_vq_diagnostics_provider_declares_all_vq_hr_targets_and_descriptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import typing

    protocols_mod, diagnostics_mod, _, _, _ = _install_nulz_diag_stubs(monkeypatch)
    # Type annotations in diagnostics.py must resolve cleanly (no missing typing.Any).
    assert typing.get_type_hints(diagnostics_mod._build_vq_diagnostic_targets)
    prov = diagnostics_mod.VqDiagnosticsProvider()

    targets = tuple(prov.diagnostic_targets())
    by_id = {t.target_id: t for t in targets}
    assert len(by_id) == len(targets) == 7
    assert "nissan.vq.srs" not in by_id
    assert by_id["nissan.vq.ecm"].protocol_id == protocols_mod.NISSAN_NCS_PROTOCOL_ID
    assert by_id["nissan.vq.ecm"].protocol_options == {"tx_id": 0x7E0, "rx_id": 0x7E8}
    assert by_id["nissan.vq.ecm"].supports_freeze_frame is False
    assert by_id["nissan.vq.tcm_can"].protocol_options == {"tx_id": 0x7E1, "rx_id": 0x7E9}
    assert by_id["nissan.vq.abs"].protocol_options == {"tx_id": 0x740, "rx_id": 0x760}
    assert by_id["nissan.vq.meter"].protocol_options == {"tx_id": 0x743, "rx_id": 0x763}
    assert by_id["nissan.vq.bcm"].protocol_options == {"tx_id": 0x745, "rx_id": 0x765}
    assert by_id["nissan.vq.ipdm"].protocol_options == {"tx_id": 0x74D, "rx_id": 0x76D}
    assert by_id["nissan.vq.tcm_kline"].protocol_id == protocols_mod.NISSAN_TCM_KLINE_PROTOCOL_ID
    assert by_id["nissan.vq.tcm_kline"].transport_hint == "kline"
    assert by_id["nissan.vq.tcm_kline"].protocol_options["target_addr"] == 0x18

    descs = prov.dtc_descriptions()
    assert descs["P1089"] == "VVEL Position Sensor Circuit Bank 1"
    assert descs["P1092"] == "VVEL Position Sensor Circuit Bank 2"
    assert descs["P1757"] == "Front Brake Solenoid Valve Circuit (RE5R05A)"
    assert descs["P1759"] == "Front Brake Solenoid Valve Function (RE5R05A)"
    assert descs["B2013"] == "ID Discord BCM - Steering Lock"
    for code in ("P1148", "P1610", "C1130", "B260F", "U1000"):
        assert descs.get(code)
    # Generic SAE codes owned by core should not be duplicated in the VQ plugin catalog.
    assert "P0300" not in descs
    assert "P1710" not in descs
    assert "P2108" not in descs
    # Human-readable module names must not clutter the UI with raw hex CAN/K-Line addresses.
    for tgt in targets:
        assert "0x" not in tgt.name


def test_nissan_ncs_clear_dtcs_falls_back_to_engineering_session_on_nrc22(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protocols_mod, _, _, NegativeResponseError, ProtocolError = _install_nulz_diag_stubs(
        monkeypatch
    )

    # Simulate bench ECM with NATS locked:
    # - 0x10 0xC0 -> 0x14 FF 00 rejects with NRC 0x22
    # - 0x10 0xFB -> 0x14 FF 00 succeeds (matching JK08A 0x0C7A78 / 1ME3B 0x127C08)
    # - SID 0x17 is only permitted in 0xC0 (flags 0x0100 in CAN App table), NOT in 0xFB
    active_session = [0x81]

    def _bench_nats_locked_ecm(sid: int, data: bytes) -> bytes:
        if sid == 0x10 and data in (b"\x81", b"\xc0", b"\xfb"):
            active_session[0] = data[0]
            return data
        if sid == 0x14 and data == b"\xff\x00":
            if active_session[0] == 0xFB:
                return b"\xff\x00"
            raise NegativeResponseError(0x14, 0x22)
        if sid == 0x17 and data == b"\xff\x00":
            if active_session[0] != 0xC0:
                raise NegativeResponseError(0x17, 0x7F)
            return b"\x00"
        raise NegativeResponseError(sid, 0x11)

    sess = protocols_mod.NissanNcsProtocol().create_session(
        _FakeUdsConnection(_bench_nats_locked_ecm)
    )
    with sess:
        assert sess.clear_dtcs() is True
        # Session must have been restored to 0xC0 so subsequent SID 0x17 succeeds.
        assert active_session[0] == 0xC0
        assert sess.read_dtcs() == []
    assert (0x10, b"\xc0") in sess.uds_calls
    assert (0x10, b"\xfb") in sess.uds_calls
    assert sess.uds_calls.count((0x10, b"\xc0")) == 2
    assert sess.uds_calls.count((0x14, b"\xff\x00")) == 2
    assert (0x10, b"\x81") in sess.uds_calls

    # If the 0x14 retry fails inside 0xFB (e.g. NRC 0x21 busy), session must still restore to 0xC0.
    active_session[0] = 0x81

    def _bench_ecm_busy_in_fb(sid: int, data: bytes) -> bytes:
        if sid == 0x10 and data in (b"\x81", b"\xc0", b"\xfb"):
            active_session[0] = data[0]
            return data
        if sid == 0x14 and data == b"\xff\x00":
            if active_session[0] == 0xFB:
                raise NegativeResponseError(0x14, 0x21)
            raise NegativeResponseError(0x14, 0x22)
        raise NegativeResponseError(sid, 0x11)

    sess_busy = protocols_mod.NissanNcsProtocol().create_session(
        _FakeUdsConnection(_bench_ecm_busy_in_fb)
    )
    with sess_busy:
        with pytest.raises(NegativeResponseError) as exc_busy:
            sess_busy.clear_dtcs()
        assert exc_busy.value.sid == 0x14
        assert exc_busy.value.nrc == 0x21
        assert active_session[0] == 0xC0

    # If a non-ECM module rejects or silently times out on 0x10 0xFB, propagate original NRC 0x22.
    for fb_err in (NegativeResponseError(0x10, 0x12), ProtocolError("ISO-TP timeout")):

        def _non_ecm_rejects_fb(sid: int, data: bytes, err=fb_err) -> bytes:
            if sid == 0x10 and data == b"\xc0":
                return b"\xc0"
            if sid == 0x10 and data == b"\xfb":
                raise err
            if sid == 0x14:
                raise NegativeResponseError(0x14, 0x22)
            raise NegativeResponseError(sid, 0x11)

        sess2 = protocols_mod.NissanNcsProtocol().create_session(
            _FakeUdsConnection(_non_ecm_rejects_fb)
        )
        with sess2:
            with pytest.raises(NegativeResponseError) as exc_info:
                sess2.clear_dtcs()
            assert exc_info.value.sid == 0x14
            assert exc_info.value.nrc == 0x22
