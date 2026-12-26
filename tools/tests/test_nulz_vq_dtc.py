"""Offline tests for VQ HR DTC protocols (Nissan NCS CAN, RE5R05A TCM K-Line) and diagnostics."""

from __future__ import annotations

import typing

import pytest
from nulz_studio_sdk import (
    NegativeResponseError,
    ProtocolError,
    TransportConfig,
    TransportConnection,
)

from tools.nulz_vq_plugin import diagnostics as diagnostics_mod
from tools.nulz_vq_plugin import protocols as protocols_mod


class _FakeUdsConnection(TransportConnection):
    def __init__(self, handler, *, listen_only: bool = False) -> None:
        super().__init__(TransportConfig(listen_only=listen_only))
        self.uds_handler = handler
        self._open = True

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False


def _make_ncs_session(handler, *, listen_only: bool = False):
    conn = _FakeUdsConnection(handler, listen_only=listen_only)
    sess = protocols_mod.NissanNcsProtocol().create_session(conn)
    uds_calls: list[tuple[int, bytes]] = []

    def _uds_request(
        sid: int,
        data: bytes = b"",
        *,
        timeout_s: float = 1.0,
        pending_timeout_s: float = 5.0,
    ) -> bytes:
        del timeout_s, pending_timeout_s
        uds_calls.append((sid, bytes(data)))
        return bytes(handler(sid, bytes(data)))

    sess.uds_request = _uds_request
    return sess, uds_calls


class _FakeKlineConnection(TransportConnection):
    """In-memory ISO 14230 K-Line responder for RE5R05A TCM tests."""

    def __init__(self, handler, *, listen_only: bool = False) -> None:
        super().__init__(TransportConfig(listen_only=listen_only))
        self._handler = handler
        self._open = True
        self.has_hardware_checksum = False
        self._rx_queue: list[bytes] = []
        self.sent_payloads: list[bytes] = []
        self.fast_init_calls = 0

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def fast_init(self, request: bytes | None = None, *, timeout_s: float = 1.5) -> bytes | None:
        del timeout_s
        assert request is not None
        self.fast_init_calls += 1
        # Parse payload from KWP2000 frame: [fmt, tgt, src, payload..., csum]
        payload = request[3:-1]
        self.sent_payloads.append(payload)
        resp_payload = self._handler(payload)
        return self._wrap_response(resp_payload)

    def write_bytes(self, data: bytes, *, strip_echo: bool = True) -> int:
        del strip_echo
        payload = data[3:-1]
        self.sent_payloads.append(payload)
        resp_payload = self._handler(payload)
        if resp_payload is not None:
            self._rx_queue.append(self._wrap_response(resp_payload))
        return len(data)

    def read_kline_message(self, *, timeout_s: float = 1.0) -> bytes:
        del timeout_s
        return self._rx_queue.pop(0) if self._rx_queue else b""

    @staticmethod
    def _wrap_response(payload: bytes) -> bytes:
        hdr = bytes((0x80 | len(payload), 0xF1, 0x18)) + payload
        return hdr + bytes((sum(hdr) & 0xFF,))


def test_nissan_ncs_read_and_clear_dtcs_with_kwp_and_uds_fallbacks() -> None:
    neg_resp_err = NegativeResponseError
    protocol_err = ProtocolError

    # 1) Primary Nissan NCS path: 10 C0 -> 17 FF 00 -> P1089 (current) + U1000 (past)
    def _ncs_kwp17(sid: int, data: bytes) -> bytes:
        if sid == 0x10 and data == b"\xc0":
            return b"\xc0"
        if sid == 0x17 and data == b"\xff\x00":
            # count=3: P1089 (0xE0 active), U1000 (0x40 confirmed), P0300 (0x20 pending)
            return bytes((3, 0x10, 0x89, 0xE0, 0xD0, 0x00, 0x40, 0x03, 0x00, 0x20))
        if sid == 0x14 and data == b"\xff\x00":
            return b"\xff\x00"
        raise neg_resp_err(sid, 0x11)

    sess, uds_calls = _make_ncs_session(_ncs_kwp17)
    with sess:
        dtcs = sess.read_dtcs()
        assert [(d.code, d.status) for d in dtcs] == [
            ("P1089", "active"),
            ("U1000", "confirmed"),
            ("P0300", "pending"),
        ]
        assert (0x10, b"\xc0") in uds_calls
        assert sess.clear_dtcs() is True
    # Closing an extended 0xC0 session restores default session 0x81 best-effort.
    assert (0x10, b"\x81") in uds_calls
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

    # 2) Fallback 0x17 NRC 0x13 (incorrectMessageLength) -> 0x18 00 FF 00;
    #    Clear 14 FF 00 NRC 0x13 -> 14 FF FF FF
    def _ncs_kwp18(sid: int, data: bytes) -> bytes:
        if sid == 0x10:
            raise neg_resp_err(sid, 0x12)
        if sid == 0x17:
            raise neg_resp_err(sid, 0x13)
        if sid == 0x18 and data == b"\x00\xff\x00":
            return bytes((1, 0x51, 0x30, 0xE0))  # C1130
        if sid == 0x14 and data == b"\xff\x00":
            raise neg_resp_err(sid, 0x13)
        if sid == 0x14 and data == b"\xff\xff\xff":
            return b""
        raise neg_resp_err(sid, 0x11)

    sess2, uds_calls2 = _make_ncs_session(_ncs_kwp18)
    with sess2:
        dtcs2 = sess2.read_dtcs()
        assert [d.code for d in dtcs2] == ["C1130"]
        assert sess2.clear_dtcs() is True
        assert (0x14, b"\xff\xff\xff") in uds_calls2

    # 3) Fallback 0x17 (NRC 0x31) + 0x18 0x00 (NRC 0x12) -> 0x18 0x02 FF 00
    def _ncs_kwp18_mask02(sid: int, data: bytes) -> bytes:
        if sid == 0x10:
            raise neg_resp_err(sid, 0x12)
        if sid == 0x17:
            raise neg_resp_err(sid, 0x31)
        if sid == 0x18 and data == b"\x00\xff\x00":
            raise neg_resp_err(sid, 0x12)
        if sid == 0x18 and data == b"\x02\xff\x00":
            return bytes((1, 0x10, 0x92, 0x60))  # P1092
        raise neg_resp_err(sid, 0x11)

    sess_m2, _ = _make_ncs_session(_ncs_kwp18_mask02)
    with sess_m2:
        dtcs_m2 = sess_m2.read_dtcs()
        assert [(d.code, d.status) for d in dtcs_m2] == [("P1092", "active")]

    # 4) Fallback 0x17 (NRC 0x31) + 0x18 (NRC 0x11) -> UDS 0x19 0x02 0xFF (no redundant 0x18 0x02)
    def _ncs_uds19(sid: int, data: bytes) -> bytes:
        if sid == 0x17:
            raise neg_resp_err(sid, 0x31)
        if sid in (0x10, 0x18):
            raise neg_resp_err(sid, 0x11)
        if sid == 0x19 and data[:1] == b"\x02":
            return bytes((0x02, 0xFF, 0x90, 0x15, 0x00, 0x08))  # B1015
        raise neg_resp_err(sid, 0x11)

    sess3, uds_calls3 = _make_ncs_session(_ncs_uds19)
    with sess3:
        dtcs3 = sess3.read_dtcs()
        assert [d.code for d in dtcs3] == ["B1015"]
        assert (0x18, b"\x02\xff\x00") not in uds_calls3

    # 5) Listen-only must block both read_dtcs and clear_dtcs
    lo_sess, _ = _make_ncs_session(_ncs_kwp17, listen_only=True)
    with lo_sess:
        with pytest.raises(protocol_err, match="listen-only"):
            lo_sess.read_dtcs()
        with pytest.raises(protocol_err, match="listen-only"):
            lo_sess.clear_dtcs()


def test_nissan_tcm_kline_session_read_clear_and_ecu_info() -> None:
    protocol_err = ProtocolError

    def _tcm_handler(payload: bytes) -> bytes:
        exact = {
            # count=2: P1757 (0x1757, confirmed), P1715 (0x1715, pending)
            b"\x18\x00\xff\x00": bytes((0x58, 2, 0x17, 0x57, 0xE0, 0x17, 0x15, 0x20)),
            b"\x14\xff\x00": b"\x54\xff\x00",
            b"\x1a\x80": b"\x5a\x8031036-JK00A",
            b"\x1a\x84": b"\x5a\x84CAL-JK00A",
        }
        if payload in exact:
            return exact[payload]
        sid = payload[0]
        if sid == 0x81:
            return bytes((0xC1, 0xEF, 0x8F))
        if sid == 0x10:
            return bytes((0x50, payload[1]))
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
        exact = {
            b"\x17\xff\x00": bytes((0x57, 1, 0xD0, 0x00, 0xE0)),  # U1000
            b"\x14\xff\x00": bytes((0x7F, 0x14, 0x13)),
            b"\x14\xff\xff\xff": b"\x54",
        }
        if payload in exact:
            return exact[payload]
        sid = payload[0]
        by_sid = {
            0x81: bytes((0xC1, 0xEF, 0x8F)),
            0x10: bytes((0x7F, 0x10, 0x11)),
            0x18: bytes((0x7F, 0x18, 0x11)),
            0x82: b"\xc2",
        }
        return by_sid.get(sid, bytes((0x7F, sid, 0x11)))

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
        with pytest.raises(protocol_err):
            silent_sess.read_ecu_info(timeout_s=0.05)
    assert silent_conn.fast_init_calls == 2  # 1 start_communication(attempts=2), not 8

    # Listen-only and missing config must fail closed on K-Line reads and clears.
    lo_conn = _FakeKlineConnection(_tcm_handler, listen_only=True)
    with protocols_mod.NissanTcmKlineProtocol().create_session(lo_conn) as lo_sess:
        with pytest.raises(protocol_err, match="listen-only"):
            lo_sess.read_dtcs()
        with pytest.raises(protocol_err, match="listen-only"):
            lo_sess.clear_dtcs()
    no_cfg_conn = _FakeKlineConnection(_tcm_handler)
    no_cfg_conn.__dict__["config"] = None
    with (
        protocols_mod.NissanTcmKlineProtocol().create_session(no_cfg_conn) as no_cfg_sess,
        pytest.raises(protocol_err, match="listen-only"),
    ):
        no_cfg_sess.read_dtcs()


def test_vq_diagnostics_provider_declares_all_vq_hr_targets_and_descriptions() -> None:
    # Type annotations in diagnostics.py must resolve cleanly.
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
        desc = descs.get(code)
        assert desc is not None and desc
    # Global Plugin API v1.0 flat map omits generic SAE OBD-II codes already in
    # Studio's built-in catalog so Nissan-specific wording (e.g. TPS Sensor 2/1
    # on P0122/P0222) does not override non-Nissan vehicles globally.
    from tools.nulz_vq_plugin.dtc_catalog import STUDIO_BUILTIN_GENERIC_SAE_CODES

    assert set(descs).isdisjoint(STUDIO_BUILTIN_GENERIC_SAE_CODES)
    # Target-scoped catalog resolves cross-module code collisions cleanly and
    # retains all 306/306 exact Nissan ECM descriptions (including P0122/P0222).
    ecm_descs = prov.dtc_descriptions_for_target("nissan.vq.ecm")
    tcm_can_descs = prov.dtc_descriptions_for_target("nissan.vq.tcm_can")
    tcm_kl_descs = prov.dtc_descriptions_for_target("nissan.vq.tcm_kline")
    assert ecm_descs["P0605"] != tcm_can_descs["P0605"]
    assert tcm_can_descs["P1815"] != tcm_kl_descs["P1815"]
    assert ecm_descs["P0122"] != ecm_descs["P0222"]
    assert prov.dtc_descriptions_for_target("nissan.vq.unknown") == {}
    # Every unique ECM DTC present across all 34 canonical layouts must be covered.
    import csv
    from pathlib import Path

    rom_dtc_csv = (
        Path(__file__).resolve().parents[2]
        / "refs"
        / "diagnostics"
        / "rom-dtc"
        / "rom_dtc_descriptors.csv"
    )
    with rom_dtc_csv.open(newline="", encoding="utf-8") as handle:
        rom_codes = {row["code"] for row in csv.DictReader(handle)}
    assert len(rom_codes) == 306
    missing_ecm = sorted(rom_codes - set(ecm_descs))
    missing_v1_combined = sorted(rom_codes - (set(descs) | STUDIO_BUILTIN_GENERIC_SAE_CODES))
    assert not missing_ecm, f"missing ECM DTC descriptions: {missing_ecm}"
    assert not missing_v1_combined, f"missing v1.0 combined DTC coverage: {missing_v1_combined}"
    # Human-readable module names must not clutter the UI with raw hex CAN/K-Line addresses.
    for tgt in targets:
        assert "0x" not in tgt.name


def test_nissan_ncs_clear_dtcs_falls_back_to_engineering_session_on_nrc22() -> None:
    neg_resp_err = NegativeResponseError
    protocol_err = ProtocolError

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
            raise neg_resp_err(0x14, 0x22)
        if sid == 0x17 and data == b"\xff\x00":
            if active_session[0] != 0xC0:
                raise neg_resp_err(0x17, 0x7F)
            return b"\x00"
        raise neg_resp_err(sid, 0x11)

    sess, uds_calls = _make_ncs_session(_bench_nats_locked_ecm)
    with sess:
        assert sess.clear_dtcs() is True
        # Session must have been restored to 0xC0 so subsequent SID 0x17 succeeds.
        assert active_session[0] == 0xC0
        assert sess.read_dtcs() == []
    assert (0x10, b"\xc0") in uds_calls
    assert (0x10, b"\xfb") in uds_calls
    assert uds_calls.count((0x10, b"\xc0")) == 2
    assert uds_calls.count((0x14, b"\xff\x00")) == 2
    assert (0x10, b"\x81") in uds_calls

    # If the 0x14 retry fails inside 0xFB (e.g. NRC 0x21 busy), session must still restore to 0xC0.
    active_session[0] = 0x81

    def _bench_ecm_busy_in_fb(sid: int, data: bytes) -> bytes:
        if sid == 0x10 and data in (b"\x81", b"\xc0", b"\xfb"):
            active_session[0] = data[0]
            return data
        if sid == 0x14 and data == b"\xff\x00":
            if active_session[0] == 0xFB:
                raise neg_resp_err(0x14, 0x21)
            raise neg_resp_err(0x14, 0x22)
        raise neg_resp_err(sid, 0x11)

    sess_busy, _ = _make_ncs_session(_bench_ecm_busy_in_fb)
    with sess_busy:
        with pytest.raises(neg_resp_err) as exc_busy:
            sess_busy.clear_dtcs()
        assert exc_busy.value.sid == 0x14
        assert exc_busy.value.nrc == 0x21
        assert active_session[0] == 0xC0

    # If a non-ECM module rejects or silently times out on 0x10 0xFB, propagate original NRC 0x22.
    for fb_err in (neg_resp_err(0x10, 0x12), protocol_err("ISO-TP timeout")):

        def _non_ecm_rejects_fb(sid: int, data: bytes, err=fb_err) -> bytes:
            if sid == 0x10 and data == b"\xc0":
                return b"\xc0"
            if sid == 0x10 and data == b"\xfb":
                raise err
            if sid == 0x14:
                raise neg_resp_err(0x14, 0x22)
            raise neg_resp_err(sid, 0x11)

        sess2, _ = _make_ncs_session(_non_ecm_rejects_fb)
        with sess2:
            with pytest.raises(neg_resp_err) as exc_info:
                sess2.clear_dtcs()
            assert exc_info.value.sid == 0x14
            assert exc_info.value.nrc == 0x22
