"""Tests for tools.consult_kb C3P decoder, parsers, SQLite builder, and queries."""

from __future__ import annotations

import json
import struct
from typing import TYPE_CHECKING

from tools import consult_kb

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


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
