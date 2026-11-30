#!/usr/bin/env python3
"""Build and query a unified local SQLite + FTS5 knowledge base from Nissan CONSULT-III Plus.

This tool ingests machine-local extracted CONSULT-III Plus assets (never committed
to Git) and optional ReproProgramming CSV catalogs into a single searchable SQLite
database with FTS5 full-text indexes:

- Localization strings (EN + RU) extracted directly from Win32 PE RT_STRING
  resources (localize_GB_*.dll, localize_RU_*.dll)
- Authoring XML files decoded from C3P's 6-bit substitution .enc format
  (Vehicles.enc, ECU_Families.enc, Unit_conversion.enc/.xml)
- All ECU variants from PDX Package/ExternalFiles/*.Obj: Data Monitor SID 0x22
  DID/CID bindings, scaling formulas, support bitmask expressions, display names,
  units, Active Tests, and Work Supports
- All DTC tables from ODX Package/BinData.7z (EV_*.Obj)
- Reprogramming upgrade mappings from ReproProgramming/*.csv (BLNK_*, REPR_*)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import sys
import xml.etree.ElementTree as ET


DEFAULT_DB_PATH = Path.home() / "tools" / "consult-kb" / "c3p_v202.sqlite"

# 64-byte 6-bit substitution table from FileIo.dll (CBinDecoder, 0x10018090).
C3P_ENC_TABLE = bytes.fromhex(
    "14171e09120a0500060b200f011b3c04"
    "03180c24381a3b080d1c3a2534153931"
    "2b36281f133f193d10161d212e11272a"
    "2d22353207330e292302303e372c2f26"
)

_C3P_ENC_INV = bytes(C3P_ENC_TABLE.index(i) for i in range(64))

_CID_RE = re.compile(
    rb"TR_ReadDataIdentifiersTable_(\d+)\|STR_ReadDataIdentifiersTable_\1\|([A-Za-z0-9_]+)"
)
_ATWS_RE = re.compile(rb"(?<![A-Za-z0-9_])(?:TCS|CSI)_(AT|WS)_([A-Za-z0-9_]+)(?!\.dll)")
_DTC_RE = re.compile(
    rb"DTC_[A-Za-z0-9_]+\x00.{0,24}?([PBCU][0-9A-F]{4})\x00.{0,12}?(\d{1,7})\x00.{0,12}?([A-Za-z0-9_.\-/\"'() ]{3,80})",
    re.S,
)
_PARAM_TOKEN_RE = re.compile(r"\b(P\d{2,4}|PR\d{3,7}|E\d{2,4}|Legacy_[A-Za-z0-9]+|ID\d+)\b")
_UNIT_CODE_RE = re.compile(rb"\x04\x00\x00\x00(U\d{3})")
_SUPPORT_EXPR_RE = re.compile(rb"MAS_[A-Za-z0-9_ &|()=<>!?:x]+")


def decode_c3p_enc(data: bytes) -> bytes:
    """Decode a CONSULT-III Plus .enc file using the FileIo.dll 6-bit table."""
    if not data or (len(data) - 1) % 3 != 0:
        raise ValueError(f"invalid .enc length {len(data)} (expected 1 + 3*N)")
    pad = data[0]
    if pad not in (0, 1, 2):
        raise ValueError(f"invalid .enc pad header {pad}")
    table = C3P_ENC_TABLE
    out = bytearray((len(data) - 1))
    dst = 0
    for i in range(1, len(data), 3):
        b0, b1, b2 = data[i], data[i + 1], data[i + 2]
        t0 = table[b0 >> 2]
        t1 = table[((b0 & 3) << 4) | (b1 >> 4)]
        t2 = table[((b1 & 0xF) << 2) | (b2 >> 6)]
        t3 = table[b2 & 0x3F]
        out[dst] = ((t0 << 2) | (t1 >> 4)) & 0xFF
        out[dst + 1] = (((t1 & 0xF) << 4) | (t2 >> 2)) & 0xFF
        out[dst + 2] = (((t2 & 3) << 6) | t3) & 0xFF
        dst += 3
    if pad == 2:
        del out[-1:]
    elif pad == 1:
        del out[-2:]
    return bytes(out)


def encode_c3p_enc(plain: bytes) -> bytes:
    """Encode bytes into the CONSULT-III Plus .enc format (inverse of decode_c3p_enc)."""
    rem = len(plain) % 3
    pad = 0 if rem == 0 else rem
    padded = plain + (b"\x00" * ((3 - rem) % 3))
    inv = _C3P_ENC_INV
    out = bytearray(1 + len(padded))
    out[0] = pad
    dst = 1
    for i in range(0, len(padded), 3):
        p0, p1, p2 = padded[i], padded[i + 1], padded[i + 2]
        e0 = inv[p0 >> 2]
        e1 = inv[((p0 & 3) << 4) | (p1 >> 4)]
        e2 = inv[((p1 & 0xF) << 2) | (p2 >> 6)]
        e3 = inv[p2 & 0x3F]
        out[dst] = ((e0 << 2) | (e1 >> 4)) & 0xFF
        out[dst + 1] = (((e1 & 0xF) << 4) | (e2 >> 2)) & 0xFF
        out[dst + 2] = (((e2 & 3) << 6) | e3) & 0xFF
        dst += 3
    return bytes(out)


def extract_pe_string_table(path: Path) -> dict[int, str]:
    """Extract Win32 PE RT_STRING (type 6) entries from a localization DLL."""
    data = path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        return {}
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off : pe_off + 4] != b"PE\x00\x00":
        return {}
    n_sec = struct.unpack_from("<H", data, pe_off + 6)[0]
    opt_sz = struct.unpack_from("<H", data, pe_off + 20)[0]
    magic = struct.unpack_from("<H", data, pe_off + 24)[0]
    dd_off = pe_off + 24 + (112 if magic == 0x20B else 96)
    res_rva, _ = struct.unpack_from("<2I", data, dd_off + 16)
    if res_rva == 0:
        return {}

    sec_off = pe_off + 24 + opt_sz
    sections = []
    for i in range(n_sec):
        s = sec_off + i * 40
        vsz, va, rsz, ra = struct.unpack_from("<4I", data, s + 8)
        sections.append((va, vsz, ra, rsz))

    def rva_to_off(rva: int) -> int | None:
        for va, vsz, ra, rsz in sections:
            if va <= rva < va + max(vsz, rsz):
                return ra + (rva - va)
        return None

    res_base = rva_to_off(res_rva)
    if res_base is None:
        return {}

    def read_dir(off: int) -> list[tuple[int, int]]:
        n_named, n_id = struct.unpack_from("<2H", data, off + 12)
        p = off + 16
        return [struct.unpack_from("<2I", data, p + i * 8) for i in range(n_named + n_id)]

    strings: dict[int, str] = {}
    for type_id, type_off in read_dir(res_base):
        if type_id != 6 or not (type_off & 0x80000000):
            continue
        for blk_id, blk_off in read_dir(res_base + (type_off & 0x7FFFFFFF)):
            if not (blk_off & 0x80000000):
                continue
            for _, leaf_off in read_dir(res_base + (blk_off & 0x7FFFFFFF)):
                if leaf_off & 0x80000000:
                    continue
                data_rva, data_sz = struct.unpack_from("<2I", data, res_base + leaf_off)
                p = rva_to_off(data_rva)
                if p is None:
                    continue
                end = p + data_sz
                base_id = (blk_id - 1) * 16
                for idx in range(16):
                    if p + 2 > end:
                        break
                    slen = struct.unpack_from("<H", data, p)[0]
                    p += 2
                    if slen:
                        strings[base_id + idx] = data[p : p + slen * 2].decode(
                            "utf-16le", errors="replace"
                        )
                        p += slen * 2
    return strings


def load_c3p_dictionaries(c3p_root: Path) -> tuple[dict[int, str], dict[int, str]]:
    """Load English (GB) and Russian (RU) string tables from Consult4 Dictionaries."""
    ddir = c3p_root / "System" / "Application" / "External" / "Dictionaries"
    en: dict[int, str] = {}
    ru: dict[int, str] = {}
    if not ddir.is_dir():
        return en, ru
    for idx, base_off in ((0, 0), (1, 65536), (2, 131072)):
        p_en = ddir / f"localize_GB_{idx}.dll"
        if p_en.is_file():
            for k, v in extract_pe_string_table(p_en).items():
                en[k + base_off] = v
        p_ru = ddir / f"localize_RU_{idx}.dll"
        if p_ru.is_file():
            for k, v in extract_pe_string_table(p_ru).items():
                ru[k + base_off] = v
    return en, ru


def _strip_xml_prolog(text: str, root_tag: str) -> str:
    idx = text.find(f"<{root_tag}")
    if idx == -1:
        raise ValueError(f"root tag <{root_tag}> not found")
    return text[idx:]


def parse_units(c3p_root: Path, en: dict[int, str], ru: dict[int, str]) -> list[tuple]:
    """Parse Unit_conversion.xml (or decoded .enc) into unit rows."""
    p_xml = (
        c3p_root
        / "System"
        / "Middleware"
        / "Nissan"
        / "DTool"
        / "PDX_Package"
        / "ExternalData"
        / "Unit_conversion.xml"
    )
    p_enc = c3p_root / "System" / "Application" / "External" / "Application" / "Unit_conversion.enc"
    if p_xml.is_file():
        text = p_xml.read_text(encoding="utf-8", errors="replace")
    elif p_enc.is_file():
        text = decode_c3p_enc(p_enc.read_bytes()).decode("utf-8", errors="replace")
    else:
        return []

    root = ET.fromstring(_strip_xml_prolog(text, "unit_conversion"))
    rows = []
    seen = set()
    for elem in root.iter("unit"):
        code = elem.attrib.get("code", "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        tid_raw = elem.attrib.get("codetext", "").strip()
        tid = int(tid_raw) if tid_raw.isdigit() else None
        rows.append(
            (
                code,
                tid,
                en.get(tid, "") if tid is not None else "",
                ru.get(tid, "") if tid is not None else "",
                elem.attrib.get("coefA", ""),
                elem.attrib.get("coefB", ""),
                elem.attrib.get("coefC", ""),
            )
        )
    return rows


def parse_ecu_families(c3p_root: Path, en: dict[int, str], ru: dict[int, str]) -> list[tuple]:
    """Parse Authoring/ECU_Families.enc."""
    p = c3p_root / "System" / "Application" / "External" / "Authoring" / "ECU_Families.enc"
    if not p.is_file():
        return []
    text = decode_c3p_enc(p.read_bytes()).decode("utf-8", errors="replace")
    root = ET.fromstring(_strip_xml_prolog(text, "ecu_families"))
    rows = []
    for elem in root.iter("ecu_family"):
        fid = elem.attrib.get("id", "").strip()
        code = elem.attrib.get("code", "") or elem.attrib.get("short_name", "")
        tid_raw = elem.attrib.get("codetext", "") or elem.attrib.get("long_codetext", "")
        tid = int(tid_raw) if tid_raw.isdigit() else None
        if fid.isdigit():
            rows.append(
                (
                    int(fid),
                    code.strip(),
                    tid,
                    en.get(tid, "") if tid is not None else "",
                    ru.get(tid, "") if tid is not None else "",
                )
            )
    return rows


def parse_vehicles(c3p_root: Path) -> list[tuple]:
    """Parse Authoring/Vehicles.enc into (type_name, diag_code, year, month, market, country, prod_code)."""
    p = c3p_root / "System" / "Application" / "External" / "Authoring" / "Vehicles.enc"
    if not p.is_file():
        return []
    text = decode_c3p_enc(p.read_bytes()).decode("utf-8", errors="replace")
    root = ET.fromstring(_strip_xml_prolog(text, "vehicles"))
    rows = []
    seen = set()
    for tn in root.iter("type_name"):
        code = tn.attrib.get("code", "").strip()
        for vr in tn.iter("vehicle_release"):
            row = (
                code,
                vr.attrib.get("diag_code", "").strip(),
                vr.attrib.get("release_year", "").strip(),
                vr.attrib.get("release_month", "").strip(),
                vr.attrib.get("market", "").strip(),
                vr.attrib.get("country", "").strip(),
                vr.attrib.get("prod_code", "").strip(),
            )
            if row not in seen:
                seen.add(row)
                rows.append(row)
    return rows


def parse_ext_obj_header(data: bytes) -> tuple[int, int, str, str] | None:
    """Parse (ev_id, family_id, sub_id, protocol) from an ExternalFiles/<EV>.Obj header."""
    if len(data) < 64 or data[4:11] != b"VERSION":
        return None
    pos = 39
    fields = []
    for _ in range(4):
        if pos + 4 > len(data):
            return None
        ln = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if ln > 64 or pos + ln > len(data):
            return None
        fields.append(data[pos : pos + ln].decode("ascii", errors="replace"))
        pos += ln
    if not (fields[0].isdigit() and fields[1].isdigit()):
        return None
    return int(fields[0]), int(fields[1]), fields[2], fields[3]


def parse_ext_obj(
    data: bytes,
    en: dict[int, str],
    ru: dict[int, str],
    unit_map: dict[str, str],
) -> tuple[tuple[int, int, str, str] | None, list[tuple], list[tuple]]:
    """Extract Data Monitor DID/CID definitions and AT/WS templates from an ExternalFiles/*.Obj."""
    hdr = parse_ext_obj_header(data)
    if hdr is None:
        return None, [], []
    ev_id, family_id, _sub_id, protocol = hdr

    # 1. Parse display blocks (df 00 00 00) -> map param_id -> (name_id, unit_code, unit_tid, inv_formula)
    display_by_pid: dict[str, tuple[int, str, int | None, str]] = {}
    for m in re.finditer(b"\xdf\x00\x00\x00", data):
        off = m.start()
        if off + 20 > len(data):
            continue
        ln1 = struct.unpack_from("<I", data, off + 8)[0]
        if not (1 <= ln1 <= 10) or off + 12 + ln1 > len(data):
            continue
        raw_nid = data[off + 12 : off + 12 + ln1]
        if not raw_nid.isdigit():
            continue
        name_id = int(raw_nid.decode("ascii"))
        d7 = data.find(b"\xd7\x00\x00\x00", off + 12 + ln1, min(len(data), off + 190))
        if d7 == -1 or d7 + 12 > len(data):
            continue
        ln_f = struct.unpack_from("<I", data, d7 + 8)[0]
        if not (1 <= ln_f <= 400) or d7 + 12 + ln_f > len(data):
            continue
        inv_formula = data[d7 + 12 : d7 + 12 + ln_f].decode("ascii", errors="replace")
        # Find parameter ID either inside inv_formula or in the trailing token after E.M.T.Y/N.U.L.L
        pm = _PARAM_TOKEN_RE.search(inv_formula)
        pid = pm.group(1) if pm else ""
        after_f = d7 + 12 + ln_f
        if not pid:
            tail = data[after_f : min(len(data), after_f + 120)]
            tm = re.search(rb"\x00([A-Za-z][A-Za-z0-9_]{2,20})\x00", tail)
            if tm:
                cand = tm.group(1).decode("ascii", errors="ignore")
                if cand not in ("EMTY", "NULL", "VALUE"):
                    pid = cand
        # Unit block (bf 00 00 00) follows the display block before the next parameter (36 01 / df 00)
        unit_code = ""
        unit_tid: int | None = None
        scan_end = min(len(data), after_f + 600)
        for boundary in (b"\x36\x01\x00\x00", b"\xdf\x00\x00\x00"):
            bpos = data.find(boundary, after_f, scan_end)
            if bpos != -1:
                scan_end = bpos
        bf = data.find(b"\xbf\x00\x00\x00", after_f, scan_end)
        if bf != -1 and bf + 16 <= len(data):
            ln_ut = struct.unpack_from("<I", data, bf + 8)[0]
            if 1 <= ln_ut <= 10 and bf + 12 + ln_ut + 4 <= len(data):
                raw_ut = data[bf + 12 : bf + 12 + ln_ut]
                if raw_ut.isdigit():
                    unit_tid = int(raw_ut.decode("ascii"))
                    uc_pos = bf + 12 + ln_ut
                    ln_uc = struct.unpack_from("<I", data, uc_pos)[0]
                    if 2 <= ln_uc <= 10 and uc_pos + 4 + ln_uc <= len(data):
                        raw_uc = data[uc_pos + 4 : uc_pos + 4 + ln_uc]
                        if re.fullmatch(rb"U[0-9A-Z]{2,6}", raw_uc):
                            unit_code = raw_uc.decode("ascii")
        if pid and pid not in display_by_pid:
            display_by_pid[pid] = (name_id, unit_code, unit_tid, inv_formula)

    # 2. Parse CID/DID bindings (TR_ReadDataIdentifiersTable_<dec>)
    monitors: list[tuple] = []
    seen_mon = set()
    for m in _CID_RE.finditer(data):
        did_dec = int(m.group(1))
        did_hex = f"0x{did_dec:04X}"
        sig_name = m.group(2).decode("ascii", errors="replace")
        off = m.start()
        win_start = max(0, off - 380)
        win = data[win_start:off]
        d7_rel = win.rfind(b"\xd7\x00\x00\x00")
        formula = ""
        pid = ""
        support = ""
        if d7_rel != -1:
            d7 = win_start + d7_rel
            if d7 + 12 <= len(data):
                ln_f = struct.unpack_from("<I", data, d7 + 8)[0]
                if 1 <= ln_f <= 350 and d7 + 12 + ln_f <= len(data):
                    formula = data[d7 + 12 : d7 + 12 + ln_f].decode("ascii", errors="replace")
            for bl in range(2, 24):
                p_off = d7 - 4 - bl
                if p_off >= win_start + 4:
                    ln_p = struct.unpack_from("<I", data, p_off - 4)[0]
                    if ln_p == bl:
                        cand = data[p_off : p_off + bl]
                        if re.fullmatch(rb"[A-Za-z0-9_]+", cand):
                            pid = cand.decode("ascii")
                            break
            pre_d7 = win[:d7_rel]
            hdr_36 = pre_d7.rfind(b"\x36\x01\x00\x00")
            sup_slice = pre_d7[hdr_36:] if hdr_36 != -1 else pre_d7
            sm_list = list(_SUPPORT_EXPR_RE.finditer(sup_slice))
            if sm_list:
                support = sm_list[-1].group(0).decode("ascii", errors="replace")

        name_id: int | None = None
        unit_code = ""
        unit_tid: int | None = None
        inv_formula = ""
        if pid and pid in display_by_pid:
            name_id, unit_code, unit_tid, inv_formula = display_by_pid[pid]

        name_en = " ".join(en.get(name_id, "").split()) if name_id is not None else ""
        name_ru = " ".join(ru.get(name_id, "").split()) if name_id is not None else ""
        unit_en = " ".join(unit_map.get(unit_code, "").split())
        if not unit_en and unit_tid is not None:
            unit_en = " ".join(en.get(unit_tid, "").split())

        key = (did_dec, pid, sig_name, formula)
        if key in seen_mon:
            continue
        seen_mon.add(key)
        monitors.append(
            (
                ev_id,
                family_id,
                protocol,
                pid,
                did_hex,
                did_dec,
                sig_name,
                name_id,
                name_en,
                name_ru,
                unit_code,
                unit_en,
                formula,
                inv_formula,
                support,
            )
        )

    # 3. Parse Active Test / Work Support entries (TCS_AT_*, TCS_WS_*, CSI_AT_*, CSI_WS_*)
    atws_rows: list[tuple] = []
    seen_atws = set()
    for m in _ATWS_RE.finditer(data):
        kind = m.group(1).decode("ascii")
        tmpl = m.group(0).decode("ascii")
        off = m.start()
        win_before = data[max(0, off - 260) : off]
        win_after = data[off : min(len(data), off + 512)]
        # Operation headers carry a 'Complex' marker right next to the template name;
        # skip inner GUIOPTION references that repeat the template name without a header.
        if b"Complex" not in win_before[-64:] and b"Complex" not in win_after[:64]:
            continue
        # Display name block: 0x000000DF <u32 obj_id> <u32 len> <ASCII text_id>
        tid: int | None = None
        df_pos = win_before.rfind(b"\xdf\x00\x00\x00")
        if df_pos != -1 and df_pos + 12 <= len(win_before):
            ln_tid = struct.unpack_from("<I", win_before, df_pos + 8)[0]
            if 1 <= ln_tid <= 10 and df_pos + 12 + ln_tid <= len(win_before):
                raw_tid = win_before[df_pos + 12 : df_pos + 12 + ln_tid]
                if raw_tid.isdigit():
                    tid = int(raw_tid.decode("ascii"))
        if tid is None:
            tids = re.findall(rb"\x00(\d{3,7})\x00", win_before[-64:])
            tid = int(tids[-1].decode("ascii")) if tids else None
        dm = re.search(rb"[A-Za-z0-9_]+\.dll", win_after[:160])
        dll_name = dm.group(0).decode("ascii") if dm else ""
        um = _UNIT_CODE_RE.search(win_after)
        ucode = um.group(1).decode("ascii") if um else ""
        fm = re.search(rb"(?:\(?X[*/+\-][^ \x00]{1,40}|\(2\*X[^ \x00]{1,40})", win_after)
        expr = fm.group(0).decode("ascii", errors="replace") if fm else ""
        k = (kind, tid, dll_name) if tid is not None else (kind, tmpl, None, dll_name)
        if k in seen_atws:
            continue
        seen_atws.add(k)
        atws_rows.append(
            (
                ev_id,
                family_id,
                protocol,
                kind,
                tmpl,
                dll_name,
                tid,
                en.get(tid, "") if tid is not None else "",
                ru.get(tid, "") if tid is not None else "",
                expr,
                ucode,
            )
        )

    return hdr, monitors, atws_rows


def parse_odx_dtcs(
    odx_path: Path,
    ev_id: int,
    family_id: int,
    protocol: str,
    en: dict[int, str],
    ru: dict[int, str],
) -> list[tuple]:
    """Extract DTC records from an ODX EV_<id>.Obj file."""
    data = odx_path.read_bytes()
    rows: list[tuple] = []
    seen = set()
    # In EV_*.Obj: length-prefixed ASCII tokens around 'DTC_DF...':
    # <code: Pxxxx> <text_id: digits> <short_tag>
    pos = 0
    while True:
        idx = data.find(b"DTC_DF", pos)
        if idx == -1:
            break
        pos = idx + 6
        chunk = data[idx : min(len(data), idx + 220)]
        tokens = [m.group(0).decode("ascii") for m in re.finditer(rb"[ -~]{3,80}", chunk)]
        dtc_code = ""
        tid: int | None = None
        short_tag = ""
        for i, tok in enumerate(tokens):
            if re.fullmatch(r"[PBCU][0-9A-F]{4}", tok):
                dtc_code = tok
                if i + 1 < len(tokens):
                    dm = re.match(r"(\d{1,7})", tokens[i + 1])
                    if dm:
                        tid = int(dm.group(1))
                if i + 2 < len(tokens) and not tokens[i + 2].startswith("DTC_"):
                    short_tag = tokens[i + 2].rstrip(".")
                break
        if dtc_code and (dtc_code, tid) not in seen:
            seen.add((dtc_code, tid))
            rows.append(
                (
                    ev_id,
                    family_id,
                    protocol,
                    dtc_code,
                    tid,
                    en.get(tid, "") if tid is not None else "",
                    ru.get(tid, "") if tid is not None else "",
                    short_tag,
                )
            )
    return rows


def parse_repro_csvs(repro_dir: Path) -> list[tuple]:
    """Parse BLNK_*.csv and REPR_*.csv reprogramming catalogs."""
    if not repro_dir.is_dir():
        return []
    files_by_lower = {p.name.lower(): p for p in repro_dir.iterdir() if p.is_file()}
    csv_paths = sorted(p for p in repro_dir.iterdir() if p.is_file() and p.suffix.lower() == ".csv")
    rows: list[tuple] = []
    for cp in csv_paths:
        if not (cp.name.upper().startswith("BLNK_") or cp.name.upper().startswith("REPR_")):
            continue
        try:
            text = cp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 4:
                continue
            rec_type = parts[0]
            src_pn = parts[1]
            # Locate target 'To:...' and .dat/.pdx/.kwp and .ini
            targets = [p[3:] for p in parts if p.startswith("To:")]
            target_pn = targets[-1] if targets else (parts[2] if len(parts) > 2 else "")
            dat_file = next(
                (p for p in parts if p.lower().endswith((".dat", ".pdx", ".kwp", ".enc", ".xcal"))),
                "",
            )
            script_ini = next((p for p in parts if p.lower().endswith(".ini")), "")
            desc = parts[-1] if parts[-1] not in (dat_file, script_ini) else ""
            dat_path = files_by_lower.get(dat_file.lower()) if dat_file else None
            dat_exists = 1 if dat_path is not None else 0
            dat_size = dat_path.stat().st_size if dat_path is not None else 0
            rows.append(
                (
                    cp.name,
                    rec_type,
                    src_pn,
                    target_pn,
                    dat_file,
                    script_ini,
                    desc,
                    dat_exists,
                    dat_size,
                )
            )
    return rows


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE strings (
    text_id INTEGER PRIMARY KEY,
    en TEXT NOT NULL,
    ru TEXT NOT NULL
);

CREATE TABLE units (
    code TEXT PRIMARY KEY,
    text_id INTEGER,
    en TEXT NOT NULL,
    ru TEXT NOT NULL,
    coef_a TEXT NOT NULL,
    coef_b TEXT NOT NULL,
    coef_c TEXT NOT NULL
);

CREATE TABLE ecu_families (
    family_id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    text_id INTEGER,
    en TEXT NOT NULL,
    ru TEXT NOT NULL
);

CREATE TABLE vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type_name TEXT NOT NULL,
    diag_code TEXT NOT NULL,
    release_year TEXT NOT NULL,
    release_month TEXT NOT NULL,
    market TEXT NOT NULL,
    country TEXT NOT NULL,
    prod_code TEXT NOT NULL
);
CREATE INDEX idx_vehicles_type ON vehicles(type_name);
CREATE INDEX idx_vehicles_diag ON vehicles(diag_code);

CREATE TABLE ecu_variants (
    ev_id INTEGER PRIMARY KEY,
    family_id INTEGER NOT NULL,
    sub_id TEXT NOT NULL,
    protocol TEXT NOT NULL,
    ext_size INTEGER NOT NULL,
    odx_size INTEGER NOT NULL
);
CREATE INDEX idx_ev_family ON ecu_variants(family_id);

CREATE TABLE data_monitors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ev_id INTEGER NOT NULL,
    family_id INTEGER NOT NULL,
    protocol TEXT NOT NULL,
    param_id TEXT NOT NULL,
    did_hex TEXT NOT NULL,
    did_dec INTEGER NOT NULL,
    signal_name TEXT NOT NULL,
    name_id INTEGER,
    name_en TEXT NOT NULL,
    name_ru TEXT NOT NULL,
    unit_code TEXT NOT NULL,
    unit_en TEXT NOT NULL,
    formula TEXT NOT NULL,
    inverse_formula TEXT NOT NULL,
    support_expr TEXT NOT NULL
);
CREATE INDEX idx_dm_did ON data_monitors(did_dec);
CREATE INDEX idx_dm_ev ON data_monitors(ev_id);
CREATE INDEX idx_dm_fam ON data_monitors(family_id);

CREATE VIRTUAL TABLE data_monitors_fts USING fts5(
    did_hex, param_id, signal_name, name_en, name_ru, unit_en, formula, support_expr,
    content='data_monitors', content_rowid='id'
);

CREATE TABLE dtcs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ev_id INTEGER NOT NULL,
    family_id INTEGER NOT NULL,
    protocol TEXT NOT NULL,
    dtc_code TEXT NOT NULL,
    text_id INTEGER,
    name_en TEXT NOT NULL,
    name_ru TEXT NOT NULL,
    short_tag TEXT NOT NULL
);
CREATE INDEX idx_dtcs_code ON dtcs(dtc_code);
CREATE INDEX idx_dtcs_fam ON dtcs(family_id);

CREATE VIRTUAL TABLE dtcs_fts USING fts5(
    dtc_code, name_en, name_ru, short_tag,
    content='dtcs', content_rowid='id'
);

CREATE TABLE atws (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ev_id INTEGER NOT NULL,
    family_id INTEGER NOT NULL,
    protocol TEXT NOT NULL,
    kind TEXT NOT NULL,
    template TEXT NOT NULL,
    dll_name TEXT NOT NULL,
    text_id INTEGER,
    name_en TEXT NOT NULL,
    name_ru TEXT NOT NULL,
    formula TEXT NOT NULL,
    unit_code TEXT NOT NULL
);
CREATE INDEX idx_atws_fam ON atws(family_id);
CREATE INDEX idx_atws_kind ON atws(kind);

CREATE VIRTUAL TABLE atws_fts USING fts5(
    kind, template, dll_name, name_en, name_ru, formula,
    content='atws', content_rowid='id'
);

CREATE TABLE repro_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_csv TEXT NOT NULL,
    record_type TEXT NOT NULL,
    source_pn TEXT NOT NULL,
    target_pn TEXT NOT NULL,
    dat_file TEXT NOT NULL,
    script_ini TEXT NOT NULL,
    description TEXT NOT NULL,
    dat_exists INTEGER NOT NULL,
    dat_size INTEGER NOT NULL
);
CREATE INDEX idx_repro_src ON repro_entries(source_pn);
CREATE INDEX idx_repro_tgt ON repro_entries(target_pn);
CREATE INDEX idx_repro_dat ON repro_entries(dat_file);

CREATE VIRTUAL TABLE repro_fts USING fts5(
    source_csv, source_pn, target_pn, dat_file, description,
    content='repro_entries', content_rowid='id'
);
"""


def build_kb(
    *,
    c3p_root: Path,
    output_db: Path,
    bindata_dir: Path | None = None,
    repro_dir: Path | None = None,
) -> dict[str, int]:
    """Build the unified SQLite + FTS5 knowledge base."""
    output_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = output_db.with_suffix(output_db.suffix + ".tmp")
    if tmp_db.exists():
        tmp_db.unlink()

    en, ru = load_c3p_dictionaries(c3p_root)
    unit_rows = parse_units(c3p_root, en, ru)
    unit_map = {r[0]: r[2] for r in unit_rows}
    fam_rows = parse_ecu_families(c3p_root, en, ru)
    veh_rows = parse_vehicles(c3p_root)

    ext_dir = (
        c3p_root / "System" / "Middleware" / "Nissan" / "DTool" / "PDX_Package" / "ExternalFiles"
    )
    ev_rows: list[tuple] = []
    dm_rows: list[tuple] = []
    atws_rows: list[tuple] = []
    dtc_rows: list[tuple] = []

    if ext_dir.is_dir():
        for obj_path in sorted(ext_dir.glob("*.Obj")):
            raw = obj_path.read_bytes()
            hdr, mons, atws = parse_ext_obj(raw, en, ru, unit_map)
            if hdr is None:
                continue
            ev_id, fam_id, sub_id, proto = hdr
            odx_path = bindata_dir / f"EV_{ev_id}.Obj" if bindata_dir else None
            odx_sz = odx_path.stat().st_size if (odx_path and odx_path.is_file()) else 0
            ev_rows.append((ev_id, fam_id, sub_id, proto, len(raw), odx_sz))
            dm_rows.extend(mons)
            atws_rows.extend(atws)
            if odx_path and odx_path.is_file():
                dtc_rows.extend(parse_odx_dtcs(odx_path, ev_id, fam_id, proto, en, ru))

    repro_rows = parse_repro_csvs(repro_dir) if repro_dir else []

    all_tids = sorted(set(en) | set(ru))
    str_rows = [(tid, en.get(tid, ""), ru.get(tid, "")) for tid in all_tids]

    conn = sqlite3.connect(tmp_db)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.executemany("INSERT INTO strings VALUES (?, ?, ?)", str_rows)
        conn.executemany("INSERT INTO units VALUES (?, ?, ?, ?, ?, ?, ?)", unit_rows)
        conn.executemany("INSERT INTO ecu_families VALUES (?, ?, ?, ?, ?)", fam_rows)
        conn.executemany(
            "INSERT INTO vehicles (type_name, diag_code, release_year, release_month, market, country, prod_code) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            veh_rows,
        )
        conn.executemany("INSERT INTO ecu_variants VALUES (?, ?, ?, ?, ?, ?)", ev_rows)
        conn.executemany(
            "INSERT INTO data_monitors (ev_id, family_id, protocol, param_id, did_hex, did_dec, "
            "signal_name, name_id, name_en, name_ru, unit_code, unit_en, formula, inverse_formula, support_expr) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            dm_rows,
        )
        conn.executemany(
            "INSERT INTO dtcs (ev_id, family_id, protocol, dtc_code, text_id, name_en, name_ru, short_tag) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            dtc_rows,
        )
        conn.executemany(
            "INSERT INTO atws (ev_id, family_id, protocol, kind, template, dll_name, text_id, "
            "name_en, name_ru, formula, unit_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            atws_rows,
        )
        conn.executemany(
            "INSERT INTO repro_entries (source_csv, record_type, source_pn, target_pn, dat_file, "
            "script_ini, description, dat_exists, dat_size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            repro_rows,
        )

        # Populate FTS5 indexes
        conn.execute("INSERT INTO data_monitors_fts(data_monitors_fts) VALUES('rebuild')")
        conn.execute("INSERT INTO dtcs_fts(dtcs_fts) VALUES('rebuild')")
        conn.execute("INSERT INTO atws_fts(atws_fts) VALUES('rebuild')")
        conn.execute("INSERT INTO repro_fts(repro_fts) VALUES('rebuild')")

        counts = {
            "strings": len(str_rows),
            "units": len(unit_rows),
            "ecu_families": len(fam_rows),
            "vehicles": len(veh_rows),
            "ecu_variants": len(ev_rows),
            "data_monitors": len(dm_rows),
            "dtcs": len(dtc_rows),
            "atws": len(atws_rows),
            "repro_entries": len(repro_rows),
        }
        meta_rows = [("schema_version", "1")] + [(f"count_{k}", str(v)) for k, v in counts.items()]
        conn.executemany("INSERT INTO meta VALUES (?, ?)", meta_rows)
        conn.commit()
    finally:
        conn.close()

    tmp_db.replace(output_db)
    return counts


def _open_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise FileNotFoundError(f"CONSULT KB database not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _fts_quote(query: str) -> str:
    tokens = [t.strip() for t in query.split() if t.strip()]
    return " ".join('"' + t.replace('"', '""') + '"' for t in tokens)


def _emit_rows(rows: list[sqlite3.Row], as_json: bool) -> None:
    if as_json:
        print(json.dumps([dict(r) for r in rows], indent=2, ensure_ascii=False))
        return
    if not rows:
        print("(no matches)")
        return
    cols = rows[0].keys()
    for r in rows:
        parts = []
        for c in cols:
            val = r[c]
            if val not in ("", None):
                sval = " ".join(str(val).split()) if isinstance(val, str) else str(val)
                parts.append(f"{c}={sval}")
        print(" | ".join(parts))


def main(argv: list[str] | None = None) -> int:
    default_db = Path(os.environ.get("CONSULT_KB_PATH", str(DEFAULT_DB_PATH)))
    parser = argparse.ArgumentParser(
        description="Build and query a unified local SQLite + FTS5 knowledge base from CONSULT-III Plus."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Build SQLite KB from extracted C3P files and ReproProgramming")
    p_build.add_argument("--c3p-root", type=Path, required=True, help="Path to extracted Consult4 directory")
    p_build.add_argument("--bindata-dir", type=Path, default=None, help="Path to unpacked BinData.7z directory")
    p_build.add_argument("--repro-dir", type=Path, default=None, help="Path to ReproProgramming directory")
    p_build.add_argument("-o", "--output", type=Path, default=default_db, help="Output SQLite path")

    def add_db_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--db", type=Path, default=default_db, help="SQLite KB path")
        p.add_argument("--json", action="store_true", help="Emit JSON output")

    p_stats = sub.add_parser("stats", help="Show KB table counts")
    add_db_flags(p_stats)

    p_did = sub.add_parser("did", help="Look up SID 0x22 DID/CID definitions (hex like 0x1107 or decimal)")
    p_did.add_argument("did", help="DID in hex (0x1107 or 1107) or decimal")
    p_did.add_argument("--family", type=int, default=None, help="Filter by ECU family ID (e.g. 1=ECM, 9=TCM)")
    p_did.add_argument("--ev", type=int, default=None, help="Filter by ECU variant ID (e.g. 147, 762, 1295)")
    p_did.add_argument("--limit", type=int, default=30)
    add_db_flags(p_did)

    p_mon = sub.add_parser("monitor", help="Full-text search Data Monitor parameters, formulas, and signals")
    p_mon.add_argument("query", help="Search words (e.g. 'IGN TIMING', 'VVEL', 'COOLAN')")
    p_mon.add_argument("--family", type=int, default=None)
    p_mon.add_argument("--ev", type=int, default=None)
    p_mon.add_argument("--limit", type=int, default=30)
    add_db_flags(p_mon)

    p_dtc = sub.add_parser("dtc", help="Look up DTC code or search DTC descriptions")
    p_dtc.add_argument("query", help="DTC code (e.g. P100A) or search words")
    p_dtc.add_argument("--family", type=int, default=None)
    p_dtc.add_argument("--limit", type=int, default=30)
    add_db_flags(p_dtc)

    p_atws = sub.add_parser("atws", help="Search Active Tests and Work Supports")
    p_atws.add_argument("query")
    p_atws.add_argument("--family", type=int, default=None)
    p_atws.add_argument("--kind", choices=("AT", "WS"), default=None)
    p_atws.add_argument("--limit", type=int, default=30)
    add_db_flags(p_atws)

    p_repro = sub.add_parser("repro", help="Search ReproProgramming upgrade catalog")
    p_repro.add_argument("query", help="Part number, engine, chassis, or trim (e.g. 'Z34 NISMO', 'VQ25HR V36')")
    p_repro.add_argument("--limit", type=int, default=30)
    add_db_flags(p_repro)

    p_veh = sub.add_parser("vehicle", help="Search vehicle/VI catalog")
    p_veh.add_argument("query", help="Chassis code or VI id (e.g. V36, Z34, VI_418)")
    p_veh.add_argument("--limit", type=int, default=30)
    add_db_flags(p_veh)

    args = parser.parse_args(argv)

    if args.cmd == "build":
        counts = build_kb(
            c3p_root=args.c3p_root,
            output_db=args.output,
            bindata_dir=args.bindata_dir,
            repro_dir=args.repro_dir,
        )
        print(f"Built CONSULT KB: {args.output} ({args.output.stat().st_size:,} bytes)")
        for k, v in counts.items():
            print(f"  {k:16s}: {v:,}")
        return 0

    conn = _open_ro(args.db)
    try:
        if args.cmd == "stats":
            rows = conn.execute("SELECT key, value FROM meta ORDER BY key").fetchall()
            _emit_rows(rows, args.json)
        elif args.cmd == "did":
            raw_did = args.did.strip()
            if raw_did.lower().startswith("0x"):
                did_dec = int(raw_did, 16)
            elif len(raw_did) == 4 and all(c in "0123456789abcdefABCDEF" for c in raw_did):
                did_dec = int(raw_did, 16)
            else:
                did_dec = int(raw_did, 10)
            sql = (
                "SELECT d.ev_id, d.family_id, d.protocol, d.did_hex, d.param_id, d.signal_name, "
                "d.name_en, d.unit_code, COALESCE(NULLIF(u.en, ''), d.unit_en) AS unit_en, "
                "d.formula, d.support_expr FROM data_monitors d "
                "LEFT JOIN units u ON u.code = d.unit_code WHERE d.did_dec = ?"
            )
            params: list[object] = [did_dec]
            if args.family is not None:
                sql += " AND d.family_id = ?"
                params.append(args.family)
            if args.ev is not None:
                sql += " AND d.ev_id = ?"
                params.append(args.ev)
            sql += " GROUP BY d.did_dec, d.signal_name, d.formula, d.name_en LIMIT ?"
            params.append(args.limit)
            _emit_rows(conn.execute(sql, params).fetchall(), args.json)
        elif args.cmd == "monitor":
            sql = (
                "SELECT d.ev_id, d.family_id, d.protocol, d.did_hex, d.param_id, d.signal_name, "
                "d.name_en, d.name_ru, d.unit_code, COALESCE(NULLIF(u.en, ''), d.unit_en) AS unit_en, "
                "d.formula, d.support_expr "
                "FROM data_monitors_fts f JOIN data_monitors d ON d.id = f.rowid "
                "LEFT JOIN units u ON u.code = d.unit_code "
                "WHERE data_monitors_fts MATCH ?"
            )
            params = [_fts_quote(args.query)]
            if args.family is not None:
                sql += " AND d.family_id = ?"
                params.append(args.family)
            if args.ev is not None:
                sql += " AND d.ev_id = ?"
                params.append(args.ev)
            sql += " GROUP BY d.did_dec, d.signal_name, d.formula, d.name_en LIMIT ?"
            params.append(args.limit)
            _emit_rows(conn.execute(sql, params).fetchall(), args.json)
        elif args.cmd == "dtc":
            q = args.query.strip().upper()
            if re.fullmatch(r"[PBCU][0-9A-F]{4}", q):
                sql = (
                    "SELECT dtc_code, family_id, protocol, name_en, name_ru, short_tag, "
                    "COUNT(DISTINCT ev_id) AS ev_count FROM dtcs WHERE dtc_code = ?"
                )
                params = [q]
                if args.family is not None:
                    sql += " AND family_id = ?"
                    params.append(args.family)
                sql += " GROUP BY dtc_code, family_id, name_en, short_tag ORDER BY ev_count DESC LIMIT ?"
                params.append(args.limit)
            else:
                sql = (
                    "SELECT d.dtc_code, d.family_id, d.name_en, d.name_ru, d.short_tag, "
                    "COUNT(DISTINCT d.ev_id) AS ev_count "
                    "FROM dtcs_fts f JOIN dtcs d ON d.id = f.rowid WHERE dtcs_fts MATCH ?"
                )
                params = [_fts_quote(args.query)]
                if args.family is not None:
                    sql += " AND d.family_id = ?"
                    params.append(args.family)
                sql += " GROUP BY d.dtc_code, d.family_id, d.name_en ORDER BY ev_count DESC LIMIT ?"
                params.append(args.limit)
            _emit_rows(conn.execute(sql, params).fetchall(), args.json)
        elif args.cmd == "atws":
            sql = (
                "SELECT a.kind, a.family_id, a.protocol, a.template, a.dll_name, a.name_en, "
                "a.name_ru, a.formula, a.unit_code, COUNT(DISTINCT a.ev_id) AS ev_count "
                "FROM atws_fts f JOIN atws a ON a.id = f.rowid WHERE atws_fts MATCH ?"
            )
            params = [_fts_quote(args.query)]
            if args.family is not None:
                sql += " AND a.family_id = ?"
                params.append(args.family)
            if args.kind is not None:
                sql += " AND a.kind = ?"
                params.append(args.kind)
            sql += " GROUP BY a.kind, a.template, a.name_en, a.formula ORDER BY ev_count DESC LIMIT ?"
            params.append(args.limit)
            _emit_rows(conn.execute(sql, params).fetchall(), args.json)
        elif args.cmd == "repro":
            sql = (
                "SELECT r.source_csv, r.source_pn, r.target_pn, r.dat_file, r.script_ini, "
                "r.description, r.dat_exists, r.dat_size "
                "FROM repro_fts f JOIN repro_entries r ON r.id = f.rowid "
                "WHERE repro_fts MATCH ? "
                "GROUP BY r.target_pn, r.dat_file, r.description LIMIT ?"
            )
            _emit_rows(conn.execute(sql, [_fts_quote(args.query), args.limit]).fetchall(), args.json)
        elif args.cmd == "vehicle":
            q = args.query.strip().upper()
            rows = conn.execute(
                "SELECT type_name, diag_code, release_year, market, country, prod_code "
                "FROM vehicles WHERE UPPER(type_name) LIKE ? OR UPPER(diag_code) LIKE ? "
                "ORDER BY type_name, release_year, diag_code LIMIT ?",
                [f"%{q}%", f"%{q}%", args.limit],
            ).fetchall()
            _emit_rows(rows, args.json)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
