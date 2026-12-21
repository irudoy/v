"""Asset decoders and binary/XML/CSV parsers for Nissan CONSULT-III Plus."""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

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
    re.DOTALL,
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
    out = bytearray(len(data) - 1)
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
