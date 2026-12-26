"""Tests for tools.consult_kb C3P decoder, parsers, SQLite builder, and queries."""

from __future__ import annotations

import json
import sqlite3
import struct
from typing import TYPE_CHECKING

import pytest

from tools import consult_kb

if TYPE_CHECKING:
    from pathlib import Path


def test_c3p_enc_roundtrip_all_padding_lengths() -> None:
    for sample in (
        b"",
        b"A",
        b"AB",
        b"ABC",
        b'<?xml version="1.0" encoding="UTF-8"?>\r\n<root id="1"/>',
        bytes(range(256)),
    ):
        enc = consult_kb.encode_c3p_enc(sample)
        assert (len(enc) - 1) % 3 == 0
        assert consult_kb.decode_c3p_enc(enc) == sample


def _make_synthetic_ext_obj(ev_id: int, family_id: int, proto: str) -> bytes:
    buf = bytearray()
    buf.extend(struct.pack("<I", 7) + b"VERSION")
    buf.extend(b"\x00" * (39 - len(buf)))
    for field in (str(ev_id), str(family_id), "1029", proto):
        fb = field.encode("ascii")
        buf.extend(struct.pack("<I", len(fb)) + fb)

    def _add_param(
        pid: bytes,
        did_dec: int,
        sig: bytes,
        f_fwd: bytes,
        f_inv: bytes,
        name_id: bytes,
        short_id: bytes,
        unit_tid: bytes,
        unit_code: bytes,
        support: bytes,
    ) -> None:
        buf.extend(b"\x36\x01\x00\x00" + struct.pack("<II", 1, len(support)) + support)
        buf.extend(struct.pack("<I", len(pid)) + pid + struct.pack("<I", 1))
        buf.extend(b"\xd7\x00\x00\x00" + struct.pack("<II", 2, len(f_fwd)) + f_fwd)
        cid_path = (
            f"CID_Record_Values_SpecA|TR_ReadDataIdentifiersTable_{did_dec}|"
            f"STR_ReadDataIdentifiersTable_{did_dec}|"
        ).encode("ascii") + sig
        buf.extend(struct.pack("<I", len(cid_path)) + cid_path)
        # Display block (df 00 00 00): name_id, short_label_id, inverse formula, trailing pid
        buf.extend(b"\xdf\x00\x00\x00" + struct.pack("<II", 3, len(name_id)) + name_id)
        buf.extend(
            b"\x00\x00\x00\x00" + struct.pack("<I", len(short_id)) + short_id + struct.pack("<I", 1)
        )
        buf.extend(b"\xd7\x00\x00\x00" + struct.pack("<II", 4, len(f_inv)) + f_inv)
        buf.extend(b"\x00\x00\x00\x00" + struct.pack("<I", len(pid)) + pid)
        # Unit block (bf 00 00 00) follows the display block of this parameter
        buf.extend(
            b"\xbf\x00\x00\x00"
            + struct.pack("<II", 5, len(unit_tid))
            + unit_tid
            + struct.pack("<I", len(unit_code))
            + unit_code
        )

    # Two consecutive parameters to verify unit_code and support_expr do not bleed across records
    _add_param(
        pid=b"P003",
        did_dec=4355,
        sig=b"_CID_3D_1103H_BATTERY_VOLT",
        f_fwd=b"(1.0 * (8*_CID_3D_1103H_BATTERY_VOLT)) /100",
        f_inv=b"(P003*100)/8",
        name_id=b"2100",
        short_id=b"2300",
        unit_tid=b"5",
        unit_code=b"U014",
        support=b"((MAS_CID_1101_1108&0x20)== 0x20)?1:0",
    )
    _add_param(
        pid=b"P104",
        did_dec=4359,
        sig=b"_CID_3D_1107H_IGN_TIMING1",
        f_fwd=b"-1 * _CID_3D_1107H_IGN_TIMING1 + 50",
        f_inv=b"(P104 - 50) / (-1)",
        name_id=b"2142",
        short_id=b"2395",
        unit_tid=b"7",
        unit_code=b"U016",
        support=b"((MAS_CID_1101_1108&0x02)== 0x02)?1:0",
    )
    # Active Test entry with real 0x000000DF display header + Complex marker
    buf.extend(b"\xdf\x00\x00\x00" + struct.pack("<II", 9, 4) + b"2142")
    buf.extend(b"\x00" * 40 + b"Complex\x00TCS_AT_14_141_01\x00ADV_TCS_AT_TEST.dll\x00")
    # Inner GUIOPTION repetition (>64B away from 'Complex') must be skipped
    buf.extend(b"\x00" * 100 + b"GUIOPTION\x00TCS_AT_14_141_01\x00OUTPUT\x00")
    return bytes(buf)


def test_build_and_query_synthetic_kb(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    c3p = tmp_path / "Consult4"
    auth = c3p / "System" / "Application" / "External" / "Authoring"
    ext = c3p / "System" / "Middleware" / "Nissan" / "DTool" / "PDX_Package" / "ExternalFiles"
    ext_data = c3p / "System" / "Middleware" / "Nissan" / "DTool" / "PDX_Package" / "ExternalData"
    bindata = tmp_path / "bindata"
    repro = tmp_path / "ReproProgramming"
    for d in (auth, ext, ext_data, bindata, repro):
        d.mkdir(parents=True, exist_ok=True)

    (ext_data / "Unit_conversion.xml").write_text(
        "<unit_conversion>"
        '<unit code="U014" codetext="5" coefA="1" coefB="0" coefC="1"/>'
        '<unit code="U016" codetext="7" coefA="1" coefB="0" coefC="1"/>'
        "</unit_conversion>",
        encoding="utf-8",
    )
    (auth / "ECU_Families.enc").write_bytes(
        consult_kb.encode_c3p_enc(
            b'<ecu_families><ecu_family id="1" code="ENGINE" codetext="100"/></ecu_families>'
        )
    )
    (auth / "Vehicles.enc").write_bytes(
        consult_kb.encode_c3p_enc(
            b'<vehicles><type_name code="V36">'
            b'<vehicle_release diag_code="VI_418" release_year="2007" '
            b'release_month="01" market="1" country="JPN" prod_code="418"/></type_name></vehicles>'
        )
    )
    (ext / "147.Obj").write_bytes(_make_synthetic_ext_obj(147, 1, "PR_DiagOnCANSpecA"))
    (bindata / "EV_147.Obj").write_bytes(
        b"\x00DTC_DF39225_410\x00\x00P100A\x00\x0064482\x00\x00VVEL_SYSTEM_B1.\x00"
    )
    (repro / "237101EK7B.dat").write_bytes(b"X" * 16)
    (repro / "BLNK_1_ALL_Ver83.4.csv").write_text(
        "B,23710-1EK7A,To:23710-1EK7B,237101EK7B.dat,CAN_ECM_SC002.ini,Z34_13MY_VQ37VHR_JPN_MT_2WD\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "kb.sqlite"
    counts = consult_kb.build_kb(
        c3p_root=c3p,
        output_db=db_path,
        bindata_dir=bindata,
        repro_dir=repro,
    )
    assert counts["units"] == 2
    assert counts["ecu_families"] == 1
    assert counts["vehicles"] == 1
    assert counts["ecu_variants"] == 1
    assert counts["data_monitors"] == 2
    assert counts["dtcs"] == 1
    assert counts["atws"] == 1
    assert counts["repro_entries"] == 1

    # Query DID 0x1107: verify unit_code is U016 (not P003's U014) and support_expr is 0x02
    assert consult_kb.main(["did", "0x1107", "--db", str(db_path), "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert rows[0]["signal_name"] == "_CID_3D_1107H_IGN_TIMING1"
    assert rows[0]["unit_code"] == "U016"
    assert rows[0]["support_expr"] == "MAS_CID_1101_1108&0x02)== 0x02)?1:0"
    assert rows[0]["formula"] == "-1 * _CID_3D_1107H_IGN_TIMING1 + 50"

    # Query DID 0x1103: verify unit_code is U014
    assert consult_kb.main(["did", "0x1103", "--db", str(db_path), "--json"]) == 0
    rows3 = json.loads(capsys.readouterr().out)
    assert len(rows3) == 1
    assert rows3[0]["unit_code"] == "U014"

    # Query DTC P100A
    assert consult_kb.main(["dtc", "P100A", "--db", str(db_path), "--json"]) == 0
    dtcs = json.loads(capsys.readouterr().out)
    assert len(dtcs) == 1
    assert dtcs[0]["short_tag"] == "VVEL_SYSTEM_B1"

    # Query repro catalog
    assert consult_kb.main(["repro", "Z34 1EK7B", "--db", str(db_path), "--json"]) == 0
    repros = json.loads(capsys.readouterr().out)
    assert len(repros) == 1
    assert repros[0]["dat_exists"] == 1
    assert repros[0]["dat_size"] == 16


def _lp_ascii(text: str) -> bytes:
    raw = text.encode("ascii")
    return struct.pack("<I", len(raw)) + raw


def _lp_sentinel(tag: bytes) -> bytes:
    return b"\x00\x00\x00\x00" + tag


def _make_structural_ext_obj(ev_id: int, family_id: int, proto: str) -> bytes:
    buf = bytearray()
    buf.extend(struct.pack("<I", 7) + b"VERSION")
    buf.extend(b"\x00" * (39 - len(buf)))
    for field in (str(ev_id), str(family_id), "1029", proto):
        buf.extend(_lp_ascii(field))

    emty = b"E\x00M\x00T\x00Y\x00"
    null = b"N\x00U\x00L\x00L\x00"

    def _add_complex(
        op_code: str,
        support: str,
        tid: str,
        tmpl: str,
        dll: str,
        cmd_indices: tuple[int, ...],
    ) -> None:
        buf.extend(b"\x67\x00\x00\x00" + struct.pack("<I", 100))
        buf.extend(_lp_ascii(support))
        buf.extend(_lp_ascii(op_code))
        buf.extend(struct.pack("<3I", 1, 0, 0))
        buf.extend(b"\xdf\x00\x00\x00" + struct.pack("<I", 101) + _lp_ascii(tid))
        buf.extend(_lp_ascii(tmpl) + _lp_sentinel(null) + _lp_ascii("Complex"))
        buf.extend(struct.pack("<I", 3) + b"\xa5\x00\x00\x00" + struct.pack("<I", 102))
        buf.extend(_lp_ascii(dll))
        for cid in cmd_indices:
            buf.extend(b"\xd4\x01\x00\x00" + struct.pack("<I", 200))
            buf.extend(_lp_ascii(op_code) + struct.pack("<I", 0x0B))
            buf.extend(_lp_sentinel(null) + _lp_sentinel(null))
            buf.extend(struct.pack("<2I", 1, 0))
            buf.extend(_lp_sentinel(emty) + _lp_sentinel(emty))
            buf.extend(struct.pack("<3I", 0, 0, cid))

    def _add_service(cmd_idx: int, service_name: str, params: tuple[tuple[str, str], ...]) -> None:
        buf.extend(b"\xff\xff\xff\xff" + (b"\x00" * 44) + b"\x4a\x00\x00\x00")
        buf.extend(struct.pack("<5I", 300, cmd_idx, 0x93, 301, len(params)))
        for pname, pval in params:
            buf.extend(b"\xe9\x00\x00\x00" + struct.pack("<I", 302))
            buf.extend(_lp_sentinel(emty) + _lp_sentinel(null) + _lp_sentinel(null))
            buf.extend(_lp_ascii(pname) + _lp_ascii(pval))
        buf.extend(_lp_ascii(service_name))

    _add_complex(
        "WSRB04",
        "((MAS_SRBLID_01_08&0x10)== 0x10)?1:0",
        "64490",
        "WS_3_64",
        "CSI_WS_3_64_2.dll",
        (931, 973),
    )
    _add_complex(
        "W015",
        "",
        "64500",
        "WS_VIN",
        "CSI_WS_VIN.dll",
        (1043,),
    )
    _add_complex(
        "DC057_2",
        "(MAS_SRBLID_11_18&128==128)?1:0",
        "24471",
        "DTCWS_01",
        "CSI_DTCWS_BA01_CAN.dll",
        (953,),
    )
    _add_service(931, "DS_StartRoutineByLocalIdentifier", (("StartRoutineLocalID_SpecA", "4"),))
    _add_service(973, "DS_StopRoutineByLocalIdentifier", (("StopRoutineLocalID_SpecA", "4"),))
    _add_service(953, "DS_StartRoutineByLocalIdentifier", (("StartRoutineLocalID_SpecA", "17"),))
    _add_service(1043, "DS_WriteDataByLocalID", (("Common_Identifier", "129"),))
    return bytes(buf)


def _make_synthetic_odx_int(entries: tuple[tuple[str, str, str], ...]) -> bytes:
    buf = bytearray(b"\x00" * 16)
    for idx, (val, key, proto) in enumerate(entries, start=1):
        buf.extend(b"\x42\x02\x00\x00" + struct.pack("<I", idx) + _lp_ascii(val))
        buf.extend(b"\xc6\x00\x00\x00" + struct.pack("<3I", idx + 10, 0, 0))
        buf.extend(b"\xb3\x02\x00\x00" + struct.pack("<I", idx + 20))
        buf.extend(_lp_ascii(key) + _lp_ascii(proto))
    return bytes(buf)


def test_structural_c3p_obj_odx_int_and_atws_gui_parsers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw_obj = _make_structural_ext_obj(147, 1, "PR_DiagOnCANSpecA")
    svcs = consult_kb.parse_ext_obj_services(raw_obj)
    assert svcs[931].sid == 0x31 and svcs[931].lid_or_rid == 4
    assert svcs[973].sid == 0x32 and svcs[973].lid_or_rid == 4
    assert svcs[953].sid == 0x31 and svcs[953].lid_or_rid == 17
    assert svcs[1043].sid == 0x3B and svcs[1043].lid_or_rid == 129

    can_int = _make_synthetic_odx_int(
        (
            ("2024", "CP_PhysicalCANRxId", "CPS_DiagOnCAN"),
            ("2016", "CP_PhysicalCANTxId", "CPS_DiagOnCAN"),
        )
    )
    info_can = consult_kb.parse_odx_int_obj(can_int)
    assert info_can.protocol_spec == "CPS_DiagOnCAN"
    assert info_can.can_tx_id == 0x7E0
    assert info_can.can_rx_id == 0x7E8
    assert info_can.ecu_address is None

    ddl2_int = _make_synthetic_odx_int((("16", "CP_PhysicalECUAddress", "CPS_DDL2"),))
    info_ddl2 = consult_kb.parse_odx_int_obj(ddl2_int)
    assert info_ddl2.protocol_spec == "CPS_DDL2"
    assert info_ddl2.ecu_address == 0x10

    gui_raw = (
        b"\x00\x00"
        + _lp_ascii("XButton3_0")
        + _lp_ascii("PREREQUEST_MESSAGE3")
        + _lp_ascii("STATUS==1?1:STATUS==2?2:255")
        + _lp_ascii("47296")
    )
    gui_spec = consult_kb.parse_atws_gui_dat(gui_raw)
    assert gui_spec.controls == ("XButton3_0", "PREREQUEST_MESSAGE3")
    assert gui_spec.expressions == ("STATUS==1?1:STATUS==2?2:255",)
    assert gui_spec.text_ids == (47296,)

    # End-to-end build_kb + commands query joins atws_commands with ecu_transport.
    c3p = tmp_path / "Consult4"
    ext = c3p / "System" / "Middleware" / "Nissan" / "DTool" / "PDX_Package" / "ExternalFiles"
    bindata = tmp_path / "bindata"
    ext.mkdir(parents=True)
    bindata.mkdir(parents=True)
    (ext / "147.Obj").write_bytes(raw_obj)
    (bindata / "INT_147.Obj").write_bytes(can_int)
    db_path = tmp_path / "structural.sqlite"
    counts = consult_kb.build_kb(c3p_root=c3p, output_db=db_path, bindata_dir=bindata)
    assert counts["atws"] == 3
    assert counts["atws_commands"] == 4
    assert counts["ecu_transport"] == 1

    assert consult_kb.main(["commands", "WSRB04", "--db", str(db_path), "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2
    assert {(r["sid_hex"], r["lid_or_rid"]) for r in rows} == {("0x31", 4), ("0x32", 4)}
    assert rows[0]["can_tx_id"] == 0x7E0 and rows[0]["can_rx_id"] == 0x7E8

    assert consult_kb.main(["commands", "0x3B", "--db", str(db_path), "--json"]) == 0
    rows_3b = json.loads(capsys.readouterr().out)
    assert len(rows_3b) == 1
    assert rows_3b[0]["op_code"] == "W015" and rows_3b[0]["lid_or_rid"] == 129

    # u32 == 103 (0x67) in obj_id (empty and non-empty support_expr) or 0x01d4 cmd_idx
    # must not falsely split Complex operation records.
    def _build_complex(obj_id: int, sup: str, op: str, cmd_indices: tuple[int, ...]) -> bytes:
        null_s = "NULL".encode("utf-16-le")
        emty_s = "EMTY".encode("utf-16-le")
        c = bytearray()
        c.extend(struct.pack("<II", 0x67, obj_id))
        c.extend(_lp_ascii(sup) + _lp_ascii(op))
        c.extend(struct.pack("<3I", 1, 0, 0))
        c.extend(b"\xdf\x00\x00\x00" + struct.pack("<I", 101) + _lp_ascii("12345"))
        c.extend(_lp_ascii("WS_TMPL") + _lp_sentinel(null_s) + _lp_ascii("Complex"))
        c.extend(struct.pack("<I", 3) + b"\xa5\x00\x00\x00" + struct.pack("<I", 102))
        c.extend(_lp_ascii("CSI_WS_3_64_2.dll"))
        for cid in cmd_indices:
            c.extend(b"\xd4\x01\x00\x00" + struct.pack("<I", 200))
            c.extend(_lp_ascii(op) + struct.pack("<I", 0x0B))
            c.extend(_lp_sentinel(null_s) + _lp_sentinel(null_s))
            c.extend(struct.pack("<2I", 1, 0))
            c.extend(_lp_sentinel(emty_s) + _lp_sentinel(emty_s))
            c.extend(struct.pack("<3I", 0, 0, cid))
        return bytes(c)

    edge_raw = (
        _build_complex(103, "", "WS_EMPTY103", (103, 901))
        + _build_complex(103, "(FLAG&1)==1", "WS_EXPR103", (902,))
        + _build_complex(104, "", "WS_AFTER", (903,))
    )
    edge_ops = consult_kb.parse_ext_obj_complex_ops(edge_raw)
    assert [(o.op_code, o.cmd_indices) for o in edge_ops] == [
        ("WS_EMPTY103", (103, 901)),
        ("WS_EXPR103", (902,)),
        ("WS_AFTER", (903,)),
    ]

    # Querying `commands` against a schema v1 SQLite database fails cleanly without traceback.
    v1_db = tmp_path / "legacy_v1.sqlite"
    with sqlite3.connect(v1_db) as v1_conn:
        v1_conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        v1_conn.execute("INSERT INTO meta VALUES ('schema_version', '1')")
        v1_conn.commit()
    with pytest.raises(SystemExit, match="schema v1"):
        consult_kb.main(["commands", "WSRB04", "--db", str(v1_db)])


def test_crc16_ccitt_false_and_x25_vin_helpers() -> None:
    import pytest

    from tools.protocols import crc16

    assert crc16.crc16_ccitt_false(b"123456789") == 0x29B1
    assert crc16.crc16_x25(b"123456789") == 0x906E
    assert crc16.crc16_x25(b"123456789").to_bytes(2, "little") == b"\x6e\x90"

    vin = "jn1cv61e07m123456"
    payload = crc16.vin_write_payload(vin)
    assert len(payload) == 19
    assert payload[:17] == b"JN1CV61E07M123456"
    assert payload[17:] == crc16.crc16_x25(b"JN1CV61E07M123456").to_bytes(2, "little")

    decoded_vin, ok = crc16.verify_vin_readback(payload)
    assert decoded_vin == "JN1CV61E07M123456" and ok is True
    _, bad_ok = crc16.verify_vin_readback(payload[:-1] + bytes([payload[-1] ^ 0xFF]))
    assert bad_ok is False

    with pytest.raises(ValueError, match="17"):
        crc16.vin_write_payload("SHORTVIN")
    with pytest.raises(ValueError, match="uppercase ASCII"):
        crc16.vin_write_payload("JN1CV61E-7M123456")
