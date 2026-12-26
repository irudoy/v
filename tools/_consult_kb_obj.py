"""Structural binary parsers for CONSULT-III Plus .Obj, ODX INT_*.Obj, and ATWS *.dat."""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass

AtwsCommandRow = tuple[
    int,  # ev_id
    int,  # family_id
    str,  # protocol
    str,  # op_code
    str,  # kind (AT | WS | DTC_WS | SYS)
    int | None,  # text_id
    str,  # name_en
    str,  # support_expr
    int,  # cmd_idx
    str,  # service_name
    str,  # sid_hex
    int | None,  # lid_or_rid
    str,  # params_json
]

EcuTransportRow = tuple[
    int,  # ev_id
    str,  # protocol_spec
    int | None,  # can_tx_id
    int | None,  # can_rx_id
    int | None,  # ecu_address
]

_UTF16_SENTINELS = frozenset({b"E\x00M\x00T\x00Y\x00", b"N\x00U\x00L\x00L\x00"})
_SVC_PREFIX_TO_SID: tuple[tuple[str, int], ...] = (
    ("DS_InputOutputControlByLocalID", 0x30),
    ("DS_StartRoutineByLocalIdentifier", 0x31),
    ("DS_StopRoutineByLocalIdentifier", 0x32),
    ("DS_RequestRoutineResultsByLocalIdentifier", 0x33),
    ("DS_WriteDataByLocalID", 0x3B),
    ("DS_ReadDataByLocalIdentifier", 0x21),
    ("DS_ReadDataByIdentifier", 0x22),
    ("DS_WriteDataByIdentifier", 0x2E),
    ("DS_InputOutputControlByIdentifier", 0x2F),
    ("DS_RoutineControl", 0x31),
    ("DS_SecurityAccess", 0x27),
    ("DS_ClearDiagnosticInformation", 0x14),
    ("DS_StartDiagnosticSession", 0x10),
)
_LID_PARAM_PREFIXES = (
    "Common_Identifier",
    "CommonIdentifier",
    "IOLocalID",
    "InputOutputLocalID",
    "IOCommonID",
    "StartRoutineLocalID",
    "StopRoutineLocalID",
    "RequestRoutineLocalID",
    "RoutineLocalID",
    "RoutineControlCommonID",
    "RoutineIdentifier",
    "RecordLocalID",
    "WriteDataLocalID",
    "WriteDataLocalIdentifier",
    "Writedataidentifier",
    "DataIdentifier",
    "Record_Id",
    "LocalID",
)
_SVC_ANCHOR = b"\xff\xff\xff\xff" + (b"\x00" * 44) + b"\x4a\x00\x00\x00"
_INT_ANCHOR = b"\xc6\x00\x00\x00"
_INT_KEYS = frozenset({"CP_PhysicalCANTxId", "CP_PhysicalCANRxId", "CP_PhysicalECUAddress"})
_UNIT_CODE_RE = re.compile(rb"\x04\x00\x00\x00(U\d{3})")
_FORMULA_RE = re.compile(rb"(?:\(?X[*/+\-][^ \x00]{1,40}|\(2\*X[^ \x00]{1,40})")
_CTRL_NAME_RE = re.compile(
    r"^(?:[Xx]?[Bb][Uu][Tt][Tt][Oo][Nn]\d*(?:_\d+)?|PREREQUEST_MESSAGE\d*|"
    r"STATIC(?:_VALUE)?_LABEL\d*|BasicListChart\d*|SHARED_DAT[AE]\d*|END\d*)$"
)
_EXPR_TOKEN_RE = re.compile(r"(?:==|!=|<=|>=|\?.*:)")


@dataclass(frozen=True)
class C3pServiceRecord:
    """One ``0x4a`` diagnostic service entry and its ``0xe9`` parameter rows."""

    cmd_idx: int
    service_name: str
    params: tuple[tuple[str, str], ...]
    sid: int | None
    lid_or_rid: int | None


@dataclass(frozen=True)
class C3pComplexOp:
    """One ``0x67`` Complex Active Test / Work Support / DTC Work Support operation."""

    op_code: str
    kind: str
    template: str
    dll_name: str
    text_id: int | None
    support_expr: str
    cmd_indices: tuple[int, ...]
    formula: str
    unit_code: str


@dataclass(frozen=True)
class OdxTransportInfo:
    """Physical CAN TX/RX or DDL2 ECU address parsed from ``INT_<ev>.Obj``."""

    protocol_spec: str
    can_tx_id: int | None
    can_rx_id: int | None
    ecu_address: int | None


@dataclass(frozen=True)
class AtwsGuiSpec:
    """UI controls, transition expressions, and string IDs from ``ATWS_GUI_File/*.dat``."""

    controls: tuple[str, ...]
    expressions: tuple[str, ...]
    text_ids: tuple[int, ...]


def _read_c3p_str(data: bytes, pos: int, *, max_len: int = 2048) -> tuple[str, int] | None:
    """Read a C3P length-prefixed ASCII string or 0-length 8-byte UTF-16LE sentinel."""
    if pos < 0 or pos + 4 > len(data):
        return None
    ln = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if ln == 0:
        if pos + 8 <= len(data) and data[pos : pos + 8] in _UTF16_SENTINELS:
            return "", pos + 8
        return "", pos
    if ln > max_len or pos + ln > len(data):
        return None
    raw = data[pos : pos + ln]
    if not all(9 <= b <= 126 for b in raw):
        return None
    return raw.decode("ascii"), pos + ln


def _infer_sid(service_name: str) -> int | None:
    for prefix, sid in _SVC_PREFIX_TO_SID:
        if service_name.startswith(prefix):
            return sid
    return None


def _infer_lid_or_rid(params: tuple[tuple[str, str], ...]) -> int | None:
    for pname, pval in params:
        if any(pname.startswith(prefix) for prefix in _LID_PARAM_PREFIXES):
            cleaned = pval.strip()
            if cleaned.isdigit():
                return int(cleaned, 10)
            if cleaned.lower().startswith("0x"):
                try:
                    return int(cleaned, 16)
                except ValueError:
                    continue
    return None


def _extract_preceding_ascii_name(data: bytes, end_pos: int) -> str | None:
    for bl in range(3, 128):
        start = end_pos - bl
        if start < 4:
            break
        if struct.unpack_from("<I", data, start - 4)[0] == bl:
            cand = data[start:end_pos]
            if cand.startswith(b"DS_") and all(32 <= b < 127 for b in cand):
                return cand.decode("ascii")
    return None


def _parse_0xe9_param(data: bytes, pos: int) -> tuple[tuple[str, str], int] | None:
    if pos + 8 > len(data) or data[pos : pos + 4] != b"\xe9\x00\x00\x00":
        return None
    cur = pos + 8  # skip tag + obj_id
    for _ in range(3):  # EMTY, NULL, NULL
        res = _read_c3p_str(data, cur, max_len=256)
        if res is None:
            return None
        _, cur = res
    name_res = _read_c3p_str(data, cur, max_len=256)
    if name_res is None:
        return None
    pname, cur = name_res
    val_res = _read_c3p_str(data, cur, max_len=512)
    if val_res is None:
        return None
    pval, cur = val_res
    return (pname, pval), cur


def _extract_trailing_service_name(data: bytes, start_pos: int, limit_pos: int) -> str | None:
    """Locate the length-prefixed ``DS_*`` service name after a ``0x4a``'s ``0xe9`` block."""
    window_end = min(len(data), limit_pos)
    pos = start_pos
    while pos < window_end:
        hit = data.find(b"DS_", pos, window_end)
        if hit == -1:
            return None
        pos = hit + 3
        if hit < 4:
            continue
        ln = struct.unpack_from("<I", data, hit - 4)[0]
        if 3 <= ln <= 128 and hit + ln <= len(data):
            cand = data[hit : hit + ln]
            if all(32 <= b < 127 for b in cand):
                return cand.decode("ascii")
    return None


def _parse_service_params(
    data: bytes, start: int, limit: int, nparams: int
) -> tuple[tuple[tuple[str, str], ...], int]:
    cur = start
    params: list[tuple[str, str]] = []
    for _ in range(nparams):
        e9_pos = data.find(b"\xe9\x00\x00\x00", cur, min(limit, cur + 512))
        if e9_pos == -1:
            break
        parsed = _parse_0xe9_param(data, e9_pos)
        if parsed is None:
            break
        pair, cur = parsed
        if pair[0]:
            params.append(pair)
    return tuple(params), cur


def parse_ext_obj_services(data: bytes) -> dict[int, C3pServiceRecord]:
    """Parse all ``0x4a`` + ``0xe9`` service-table entries from an ``ExternalFiles/*.Obj`` blob."""
    services: dict[int, C3pServiceRecord] = {}
    hits: list[int] = []
    search_pos = 0
    while (hit := data.find(_SVC_ANCHOR, search_pos)) != -1:
        hits.append(hit)
        search_pos = hit + 4

    anchor_len = len(_SVC_ANCHOR)
    for idx, hit in enumerate(hits):
        hdr_pos = hit + anchor_len
        if hdr_pos + 20 > len(data):
            continue
        _obj_id, cmd_idx, list_tag, _list_id, nparams = struct.unpack_from("<5I", data, hdr_pos)
        if list_tag != 0x93 or nparams > 64:
            continue
        next_hit = hits[idx + 1] if idx + 1 < len(hits) else min(len(data), hdr_pos + 4096)
        param_tuple, cur = _parse_service_params(data, hdr_pos + 20, next_hit, nparams)
        svc_name = _extract_trailing_service_name(
            data, cur, next_hit + 4
        ) or _extract_preceding_ascii_name(data, hit)
        if svc_name is None or not svc_name:
            continue
        services.setdefault(
            cmd_idx,
            C3pServiceRecord(
                cmd_idx=cmd_idx,
                service_name=svc_name,
                params=param_tuple,
                sid=_infer_sid(svc_name),
                lid_or_rid=_infer_lid_or_rid(param_tuple),
            ),
        )
    return services


def _classify_complex_kind(op_code: str, template: str, dll_name: str) -> str:
    upper_op = op_code.upper()
    upper_t = template.upper()
    upper_dll = dll_name.upper()
    if "DTCWS" in upper_dll or upper_op.startswith("DC"):
        return "DTC_WS"
    if "_AT_" in upper_t or "_AT_" in upper_dll or upper_t.startswith("AT_"):
        return "AT"
    if "_WS_" in upper_t or "_WS_" in upper_dll or upper_t.startswith("WS_"):
        return "WS"
    if upper_op.startswith(("A0", "AC")):
        return "AT"
    if upper_op.startswith(("W0", "WS")):
        return "WS"
    return "SYS"


def _skip_c3p_strings(data: bytes, pos: int, count: int) -> int | None:
    cur = pos
    for _ in range(count):
        res = _read_c3p_str(data, cur, max_len=128)
        if res is None:
            return None
        _, cur = res
    return cur


def _parse_0x01d4_cmd_idx(chunk: bytes, hit: int) -> int | None:
    cur = _skip_c3p_strings(chunk, hit + 8, 1)
    if cur is None:
        return None
    cur = _skip_c3p_strings(chunk, cur + 4, 2)
    if cur is None or cur + 8 > len(chunk):
        return None
    cur = _skip_c3p_strings(chunk, cur + 8, 2)
    if cur is None or cur + 12 > len(chunk):
        return None
    _u4, _u5, cmd_idx = struct.unpack_from("<3I", chunk, cur)
    return cmd_idx if 0 < cmd_idx < 100_000 else None


def _extract_0x01d4_cmd_indices(chunk: bytes) -> tuple[int, ...]:
    """Walk ``0x000001d4`` sub-operation records field-by-field to recover ``cmd_idx`` links."""
    found: list[int] = []
    pos = 0
    while (hit := chunk.find(b"\xd4\x01\x00\x00", pos)) != -1:
        pos = hit + 4
        cmd_idx = _parse_0x01d4_cmd_idx(chunk, hit)
        if cmd_idx is not None and cmd_idx not in found:
            found.append(cmd_idx)
    return tuple(found)


def _extract_complex_template(chunk: bytes, cpx_pos: int) -> str:
    pre_cpx = chunk[max(0, cpx_pos - 96) : cpx_pos]
    t_end = len(pre_cpx) - 12  # 4B len=0 + 8B N.U.L.L.
    for bl in range(3, 64):
        t_start = t_end - bl
        if t_start >= 4 and struct.unpack_from("<I", pre_cpx, t_start - 4)[0] == bl:
            cand = pre_cpx[t_start:t_end]
            if all(32 <= b < 127 for b in cand):
                return cand.decode("ascii")
    return ""


def _parse_single_complex_op(data: bytes, start: int, end: int) -> C3pComplexOp | None:
    sup_res = _read_c3p_str(data, start + 8, max_len=1024)
    if sup_res is None:
        return None
    support_expr, cur = sup_res
    op_res = _read_c3p_str(data, cur, max_len=64)
    if op_res is None:
        return None
    op_code = op_res[0]
    if not op_code or not re.fullmatch(r"[A-Za-z0-9_.-]{2,48}", op_code):
        return None

    chunk = data[start:end]
    cpx_pos = chunk.find(b"\x07\x00\x00\x00Complex")
    if cpx_pos == -1 or cpx_pos > 1024:
        return None
    text_id: int | None = None
    df_pos = chunk.find(b"\xdf\x00\x00\x00", 0, cpx_pos)
    if df_pos != -1 and df_pos + 12 <= cpx_pos:
        tid_res = _read_c3p_str(chunk, df_pos + 8, max_len=16)
        if tid_res is not None and tid_res[0].isdigit():
            text_id = int(tid_res[0])

    template = _extract_complex_template(chunk, cpx_pos)
    dll_name = ""
    a5_pos = chunk.find(b"\xa5\x00\x00\x00", cpx_pos, min(len(chunk), cpx_pos + 64))
    if a5_pos != -1:
        dll_res = _read_c3p_str(chunk, a5_pos + 8, max_len=128)
        if dll_res is not None and dll_res[0].lower().endswith(".dll"):
            dll_name = dll_res[0]

    head_slice = chunk[: min(len(chunk), 4096)]
    um = _UNIT_CODE_RE.search(head_slice)
    fm = _FORMULA_RE.search(head_slice)
    return C3pComplexOp(
        op_code=op_code,
        kind=_classify_complex_kind(op_code, template, dll_name),
        template=template,
        dll_name=dll_name,
        text_id=text_id,
        support_expr=support_expr,
        cmd_indices=_extract_0x01d4_cmd_indices(chunk),
        formula=fm.group(0).decode("ascii", errors="replace") if fm else "",
        unit_code=um.group(1).decode("ascii") if um else "",
    )


_COMPLEX_MARKER = b"\x07\x00\x00\x00Complex"


def _match_complex_op_header(data: bytes, hit: int) -> int | None:
    """Validate a candidate ``0x67`` Complex op header and return the offset after ``Complex``."""
    sup_res = _read_c3p_str(data, hit + 8, max_len=1024)
    if sup_res is None:
        return None
    op_res = _read_c3p_str(data, sup_res[1], max_len=64)
    if op_res is None or not op_res[0] or not re.fullmatch(r"[A-Za-z0-9_.-]{2,48}", op_res[0]):
        return None
    cpx_abs = data.find(_COMPLEX_MARKER, op_res[1], min(len(data), hit + 1024))
    if cpx_abs == -1:
        return None
    return cpx_abs + len(_COMPLEX_MARKER)


def parse_ext_obj_complex_ops(data: bytes) -> list[C3pComplexOp]:
    """Parse all ``0x67`` Complex AT/WS/DTC_WS operation records from an ``ExternalFiles/*.Obj``."""
    starts: list[int] = []
    pos = 0
    while True:
        hit = data.find(b"\x67\x00\x00\x00", pos)
        if hit == -1:
            break
        after_cpx = _match_complex_op_header(data, hit)
        if after_cpx is not None:
            starts.append(hit)
            pos = after_cpx
        else:
            pos = hit + 4

    ops: list[C3pComplexOp] = []
    seen: set[tuple[str, int | None, str]] = set()
    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else min(len(data), start + 65536)
        parsed = _parse_single_complex_op(data, start, end)
        if parsed is None:
            continue
        dedup_key = (parsed.op_code, parsed.text_id, parsed.dll_name)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        ops.append(parsed)
    return ops


def link_ext_obj_atws_commands(
    data: bytes,
    hdr: tuple[int, int, str, str],
    en: dict[int, str],
) -> tuple[list[C3pComplexOp], list[AtwsCommandRow]]:
    """Parse ``0x67`` Complex ops and link each sub-operation ``cmd_idx`` to ``0x4a`` services."""
    ev_id, family_id, _sub_id, protocol = hdr
    services = parse_ext_obj_services(data)
    ops = parse_ext_obj_complex_ops(data)
    cmd_rows: list[AtwsCommandRow] = []
    for op in ops:
        name_en = " ".join(en.get(op.text_id, "").split()) if op.text_id is not None else ""
        for cmd_idx in op.cmd_indices:
            svc = services.get(cmd_idx)
            if svc is None:
                continue
            sid_hex = f"0x{svc.sid:02X}" if svc.sid is not None else ""
            params_json = json.dumps(dict(svc.params), separators=(",", ":"), ensure_ascii=True)
            cmd_rows.append(
                (
                    ev_id,
                    family_id,
                    protocol,
                    op.op_code,
                    op.kind,
                    op.text_id,
                    name_en,
                    op.support_expr,
                    cmd_idx,
                    svc.service_name,
                    sid_hex,
                    svc.lid_or_rid,
                    params_json,
                )
            )
    return ops, cmd_rows


def _read_preceding_digits(data: bytes, end_pos: int) -> int | None:
    for bl in range(1, 12):
        v_start = end_pos - bl
        if v_start < 4:
            break
        if struct.unpack_from("<I", data, v_start - 4)[0] == bl:
            cand = data[v_start:end_pos]
            if cand.isdigit():
                return int(cand.decode("ascii"), 10)
    return None


def _parse_odx_int_entry(data: bytes, c6: int) -> tuple[str, int, str] | None:
    """Parse one ``<val> 0xC6 .. 0x02B3 <key> <proto>`` entry in ``INT_<ev>.Obj``."""
    if c6 + 24 > len(data) or data[c6 + 16 : c6 + 20] != b"\xb3\x02\x00\x00":
        return None
    key_res = _read_c3p_str(data, c6 + 24, max_len=64)
    if key_res is None or key_res[0] not in _INT_KEYS:
        return None
    key_name, after_key = key_res
    val_int = _read_preceding_digits(data, c6)
    if val_int is None:
        return None
    proto_res = _read_c3p_str(data, after_key, max_len=64)
    return key_name, val_int, (proto_res[0] if proto_res is not None else "")


def parse_odx_int_obj(data: bytes) -> OdxTransportInfo:
    """Extract CAN TX/RX IDs or DDL2 ECU address from an ODX ``INT_<ev>.Obj`` file."""
    protocol_spec = ""
    values: dict[str, int] = {}
    pos = 0
    while (c6 := data.find(_INT_ANCHOR, pos)) != -1:
        pos = c6 + 4
        entry = _parse_odx_int_entry(data, c6)
        if entry is None:
            continue
        key_name, val_int, proto = entry
        values[key_name] = val_int
        if proto and not protocol_spec:
            protocol_spec = proto

    return OdxTransportInfo(
        protocol_spec=protocol_spec,
        can_tx_id=values.get("CP_PhysicalCANTxId"),
        can_rx_id=values.get("CP_PhysicalCANRxId"),
        ecu_address=values.get("CP_PhysicalECUAddress"),
    )


def parse_atws_gui_dat(data: bytes) -> AtwsGuiSpec:
    """Extract UI controls, state expressions, and string IDs from ``ATWS_GUI_File/*.dat``."""
    controls: list[str] = []
    expressions: list[str] = []
    text_ids: list[int] = []
    seen_ctrl: set[str] = set()
    seen_expr: set[str] = set()
    seen_tid: set[int] = set()

    pos = 0
    end = len(data)
    while pos + 4 <= end:
        ln = struct.unpack_from("<I", data, pos)[0]
        if 1 <= ln <= 256 and pos + 4 + ln <= end:
            raw = data[pos + 4 : pos + 4 + ln]
            if all(32 <= b < 127 for b in raw):
                tok = raw.decode("ascii")
                if tok.isdigit() and 2 <= len(tok) <= 7:
                    tid = int(tok)
                    if tid not in seen_tid:
                        seen_tid.add(tid)
                        text_ids.append(tid)
                elif _CTRL_NAME_RE.match(tok) and tok not in seen_ctrl:
                    seen_ctrl.add(tok)
                    controls.append(tok)
                elif _EXPR_TOKEN_RE.search(tok) and tok not in seen_expr:
                    seen_expr.add(tok)
                    expressions.append(tok)
                pos += 4 + ln
                continue
        pos += 1

    return AtwsGuiSpec(
        controls=tuple(controls),
        expressions=tuple(expressions),
        text_ids=tuple(text_ids),
    )


__all__ = [
    "AtwsCommandRow",
    "AtwsGuiSpec",
    "C3pComplexOp",
    "C3pServiceRecord",
    "EcuTransportRow",
    "OdxTransportInfo",
    "link_ext_obj_atws_commands",
    "parse_atws_gui_dat",
    "parse_ext_obj_complex_ops",
    "parse_ext_obj_services",
    "parse_odx_int_obj",
]
