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
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from tools._consult_kb_obj import (
    parse_atws_gui_dat,
    parse_ext_obj_complex_ops,
    parse_ext_obj_services,
    parse_odx_int_obj,
)
from tools._consult_kb_parsers import (
    _ATWS_RE,
    _C3P_ENC_INV,
    _CID_RE,
    _DTC_RE,
    _PARAM_TOKEN_RE,
    _SUPPORT_EXPR_RE,
    _UNIT_CODE_RE,
    C3P_ENC_TABLE,
    _strip_xml_prolog,
    decode_c3p_enc,
    encode_c3p_enc,
    extract_pe_string_table,
    load_c3p_dictionaries,
    parse_ecu_families,
    parse_ext_obj,
    parse_ext_obj_full,
    parse_ext_obj_header,
    parse_odx_dtcs,
    parse_repro_csvs,
    parse_units,
    parse_vehicles,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from tools._consult_kb_obj import AtwsCommandRow, EcuTransportRow
    from tools._consult_kb_parsers import (
        AtwsRow,
        DtcRow,
        MonitorRow,
    )

EvRow = tuple[int, int, str, str, int, int]

__all__ = [
    "C3P_ENC_TABLE",
    "DEFAULT_DB_PATH",
    "SCHEMA_SQL",
    "_ATWS_RE",
    "_C3P_ENC_INV",
    "_CID_RE",
    "_DTC_RE",
    "_PARAM_TOKEN_RE",
    "_SUPPORT_EXPR_RE",
    "_UNIT_CODE_RE",
    "_strip_xml_prolog",
    "build_kb",
    "decode_c3p_enc",
    "encode_c3p_enc",
    "extract_pe_string_table",
    "load_c3p_dictionaries",
    "main",
    "parse_atws_gui_dat",
    "parse_ecu_families",
    "parse_ext_obj",
    "parse_ext_obj_complex_ops",
    "parse_ext_obj_full",
    "parse_ext_obj_header",
    "parse_ext_obj_services",
    "parse_odx_dtcs",
    "parse_odx_int_obj",
    "parse_repro_csvs",
    "parse_units",
    "parse_vehicles",
]


DEFAULT_DB_PATH = Path.home() / "tools" / "consult-kb" / "c3p_v202.sqlite"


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

CREATE TABLE atws_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ev_id INTEGER NOT NULL,
    family_id INTEGER NOT NULL,
    protocol TEXT NOT NULL,
    op_code TEXT NOT NULL,
    kind TEXT NOT NULL,
    text_id INTEGER,
    name_en TEXT NOT NULL,
    support_expr TEXT NOT NULL,
    cmd_idx INTEGER NOT NULL,
    service_name TEXT NOT NULL,
    sid_hex TEXT NOT NULL,
    lid_or_rid INTEGER,
    params_json TEXT NOT NULL
);
CREATE INDEX idx_atws_cmd_ev ON atws_commands(ev_id);
CREATE INDEX idx_atws_cmd_op ON atws_commands(op_code);
CREATE INDEX idx_atws_cmd_sid ON atws_commands(sid_hex, lid_or_rid);

CREATE TABLE ecu_transport (
    ev_id INTEGER PRIMARY KEY,
    protocol_spec TEXT NOT NULL,
    can_tx_id INTEGER,
    can_rx_id INTEGER,
    ecu_address INTEGER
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


def _collect_ext_rows(
    ext_dir: Path,
    bindata_dir: Path | None,
    en: dict[int, str],
    ru: dict[int, str],
    unit_map: dict[str, str],
) -> tuple[
    list[EvRow],
    list[MonitorRow],
    list[AtwsRow],
    list[AtwsCommandRow],
    list[DtcRow],
    list[EcuTransportRow],
]:
    ev_rows: list[EvRow] = []
    dm_rows: list[MonitorRow] = []
    atws_rows: list[AtwsRow] = []
    cmd_rows: list[AtwsCommandRow] = []
    dtc_rows: list[DtcRow] = []
    transport_rows: list[EcuTransportRow] = []
    if not ext_dir.is_dir():
        return ev_rows, dm_rows, atws_rows, cmd_rows, dtc_rows, transport_rows
    for obj_path in sorted(ext_dir.glob("*.Obj")):
        raw = obj_path.read_bytes()
        hdr, mons, atws, cmds = parse_ext_obj_full(raw, en, ru, unit_map)
        if hdr is None:
            continue
        ev_id, fam_id, sub_id, proto = hdr
        odx_path = bindata_dir / f"EV_{ev_id}.Obj" if bindata_dir else None
        odx_sz = odx_path.stat().st_size if (odx_path and odx_path.is_file()) else 0
        ev_rows.append((ev_id, fam_id, sub_id, proto, len(raw), odx_sz))
        dm_rows.extend(mons)
        atws_rows.extend(atws)
        cmd_rows.extend(cmds)
        if odx_path and odx_path.is_file():
            dtc_rows.extend(parse_odx_dtcs(odx_path, ev_id, fam_id, proto, en, ru))
        int_path = bindata_dir / f"INT_{ev_id}.Obj" if bindata_dir else None
        if int_path and int_path.is_file():
            info = parse_odx_int_obj(int_path.read_bytes())
            if info.can_tx_id is not None or info.ecu_address is not None:
                transport_rows.append(
                    (ev_id, info.protocol_spec, info.can_tx_id, info.can_rx_id, info.ecu_address)
                )
    return ev_rows, dm_rows, atws_rows, cmd_rows, dtc_rows, transport_rows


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
    ev_rows, dm_rows, atws_rows, cmd_rows, dtc_rows, transport_rows = _collect_ext_rows(
        ext_dir, bindata_dir, en, ru, unit_map
    )
    repro_rows = parse_repro_csvs(repro_dir) if repro_dir else []
    str_rows = [(tid, en.get(tid, ""), ru.get(tid, "")) for tid in sorted(set(en) | set(ru))]

    conn = sqlite3.connect(tmp_db)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.executemany("INSERT INTO strings VALUES (?, ?, ?)", str_rows)
        conn.executemany("INSERT INTO units VALUES (?, ?, ?, ?, ?, ?, ?)", unit_rows)
        conn.executemany("INSERT INTO ecu_families VALUES (?, ?, ?, ?, ?)", fam_rows)
        conn.executemany(
            "INSERT INTO vehicles (type_name, diag_code, release_year, release_month, "
            "market, country, prod_code) VALUES (?, ?, ?, ?, ?, ?, ?)",
            veh_rows,
        )
        conn.executemany("INSERT INTO ecu_variants VALUES (?, ?, ?, ?, ?, ?)", ev_rows)
        conn.executemany(
            "INSERT INTO data_monitors (ev_id, family_id, protocol, param_id, did_hex, "
            "did_dec, signal_name, name_id, name_en, name_ru, unit_code, unit_en, formula, "
            "inverse_formula, support_expr) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            dm_rows,
        )
        conn.executemany(
            "INSERT INTO dtcs (ev_id, family_id, protocol, dtc_code, text_id, name_en, "
            "name_ru, short_tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            dtc_rows,
        )
        conn.executemany(
            "INSERT INTO atws (ev_id, family_id, protocol, kind, template, dll_name, text_id, "
            "name_en, name_ru, formula, unit_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            atws_rows,
        )
        conn.executemany(
            "INSERT INTO atws_commands (ev_id, family_id, protocol, op_code, kind, text_id, "
            "name_en, support_expr, cmd_idx, service_name, sid_hex, lid_or_rid, params_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            cmd_rows,
        )
        conn.executemany(
            "INSERT INTO ecu_transport (ev_id, protocol_spec, can_tx_id, can_rx_id, ecu_address) "
            "VALUES (?, ?, ?, ?, ?)",
            transport_rows,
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
            "atws_commands": len(cmd_rows),
            "ecu_transport": len(transport_rows),
            "repro_entries": len(repro_rows),
        }
        meta_rows = [("schema_version", "2"), *((f"count_{k}", str(v)) for k, v in counts.items())]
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


def _emit_rows(rows: list[sqlite3.Row], *, as_json: bool) -> None:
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


def _build_parser(default_db: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Build and query a unified local SQLite + FTS5 knowledge base from CONSULT-III Plus."
        )
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser(
        "build", help="Build SQLite KB from extracted C3P files and ReproProgramming"
    )
    p_build.add_argument(
        "--c3p-root", type=Path, required=True, help="Path to extracted Consult4 directory"
    )
    p_build.add_argument(
        "--bindata-dir", type=Path, default=None, help="Path to unpacked BinData.7z directory"
    )
    p_build.add_argument(
        "--repro-dir", type=Path, default=None, help="Path to ReproProgramming directory"
    )
    p_build.add_argument("-o", "--output", type=Path, default=default_db, help="Output SQLite path")

    def add_db_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--db", type=Path, default=default_db, help="SQLite KB path")
        p.add_argument("--json", action="store_true", help="Emit JSON output")

    add_db_flags(sub.add_parser("stats", help="Show KB table counts"))

    p_did = sub.add_parser(
        "did", help="Look up SID 0x22 DID/CID definitions (hex like 0x1107 or decimal)"
    )
    p_did.add_argument("did", help="DID in hex (0x1107 or 1107) or decimal")
    p_did.add_argument(
        "--family", type=int, default=None, help="Filter by ECU family ID (e.g. 1=ECM, 9=TCM)"
    )
    p_did.add_argument(
        "--ev", type=int, default=None, help="Filter by ECU variant ID (e.g. 147, 762, 1295)"
    )
    p_did.add_argument("--limit", type=int, default=30)
    add_db_flags(p_did)

    p_mon = sub.add_parser(
        "monitor", help="Full-text search Data Monitor parameters, formulas, and signals"
    )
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
    p_atws.add_argument("--kind", choices=("AT", "WS", "DTC_WS", "SYS"), default=None)
    p_atws.add_argument("--limit", type=int, default=30)
    add_db_flags(p_atws)

    p_cmd = sub.add_parser("commands", help="Look up structural AT/WS wire commands (SID/LID/RID)")
    p_cmd.add_argument("query", help="Operation code (e.g. WSRB04, W015) or SID hex (0x31)")
    p_cmd.add_argument("--ev", type=int, default=None)
    p_cmd.add_argument("--family", type=int, default=None)
    p_cmd.add_argument("--limit", type=int, default=30)
    add_db_flags(p_cmd)

    p_repro = sub.add_parser("repro", help="Search ReproProgramming upgrade catalog")
    p_repro.add_argument(
        "query", help="Part number, engine, chassis, or trim (e.g. 'Z34 NISMO', 'VQ25HR V36')"
    )
    p_repro.add_argument("--limit", type=int, default=30)
    add_db_flags(p_repro)

    p_veh = sub.add_parser("vehicle", help="Search vehicle/VI catalog")
    p_veh.add_argument("query", help="Chassis code or VI id (e.g. V36, Z34, VI_418)")
    p_veh.add_argument("--limit", type=int, default=30)
    add_db_flags(p_veh)
    return parser


def _fetchall_rows(
    conn: sqlite3.Connection,
    sql: str,
    params: Sequence[object] = (),
) -> list[sqlite3.Row]:
    return [row for row in conn.execute(sql, params).fetchall() if isinstance(row, sqlite3.Row)]


def _query_stats(conn: sqlite3.Connection, _args: argparse.Namespace) -> list[sqlite3.Row]:
    return _fetchall_rows(conn, "SELECT key, value FROM meta ORDER BY key")


def _query_did(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    raw_did = args.did.strip()
    is_hex = raw_did.lower().startswith("0x") or (
        len(raw_did) == 4 and all(c in "0123456789abcdefABCDEF" for c in raw_did)
    )
    did_dec = int(raw_did, 16) if is_hex else int(raw_did, 10)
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
    return _fetchall_rows(conn, sql, params)


def _query_monitor(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    sql = (
        "SELECT d.ev_id, d.family_id, d.protocol, d.did_hex, d.param_id, d.signal_name, "
        "d.name_en, d.name_ru, d.unit_code, COALESCE(NULLIF(u.en, ''), d.unit_en) "
        "AS unit_en, d.formula, d.support_expr "
        "FROM data_monitors_fts f JOIN data_monitors d ON d.id = f.rowid "
        "LEFT JOIN units u ON u.code = d.unit_code "
        "WHERE data_monitors_fts MATCH ?"
    )
    params: list[object] = [_fts_quote(args.query)]
    if args.family is not None:
        sql += " AND d.family_id = ?"
        params.append(args.family)
    if args.ev is not None:
        sql += " AND d.ev_id = ?"
        params.append(args.ev)
    sql += " GROUP BY d.did_dec, d.signal_name, d.formula, d.name_en LIMIT ?"
    params.append(args.limit)
    return _fetchall_rows(conn, sql, params)


def _query_dtc(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    q = args.query.strip().upper()
    if re.fullmatch(r"[PBCU][0-9A-F]{4}", q):
        sql = (
            "SELECT dtc_code, family_id, protocol, name_en, name_ru, short_tag, "
            "COUNT(DISTINCT ev_id) AS ev_count FROM dtcs WHERE dtc_code = ?"
        )
        params: list[object] = [q]
        if args.family is not None:
            sql += " AND family_id = ?"
            params.append(args.family)
        sql += " GROUP BY dtc_code, family_id, name_en, short_tag ORDER BY ev_count DESC LIMIT ?"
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
    return _fetchall_rows(conn, sql, params)


def _query_atws(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    sql = (
        "SELECT a.kind, a.family_id, a.protocol, a.template, a.dll_name, a.name_en, "
        "a.name_ru, a.formula, a.unit_code, COUNT(DISTINCT a.ev_id) AS ev_count "
        "FROM atws_fts f JOIN atws a ON a.id = f.rowid WHERE atws_fts MATCH ?"
    )
    params: list[object] = [_fts_quote(args.query)]
    if args.family is not None:
        sql += " AND a.family_id = ?"
        params.append(args.family)
    if args.kind is not None:
        sql += " AND a.kind = ?"
        params.append(args.kind)
    sql += " GROUP BY a.kind, a.template, a.name_en, a.formula ORDER BY ev_count DESC LIMIT ?"
    params.append(args.limit)
    return _fetchall_rows(conn, sql, params)


def _has_v2_command_tables(conn: sqlite3.Connection) -> bool:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name IN ('atws_commands', 'ecu_transport')"
    ).fetchall()
    return len(rows) == 2


def _query_commands(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    if not _has_v2_command_tables(conn):
        raise SystemExit(
            f"CONSULT KB at {args.db} uses schema v1 (missing atws_commands/ecu_transport "
            f"tables). Rebuild with: uv run python -m tools.consult_kb build --output {args.db}"
        )
    q = args.query.strip()
    sql = (
        "SELECT c.ev_id, c.family_id, c.protocol, c.op_code, c.kind, c.name_en, "
        "c.support_expr, c.cmd_idx, c.service_name, c.sid_hex, c.lid_or_rid, "
        "t.can_tx_id, t.can_rx_id, t.ecu_address "
        "FROM atws_commands c LEFT JOIN ecu_transport t ON t.ev_id = c.ev_id WHERE "
    )
    params: list[object] = []
    if re.fullmatch(r"0[xX][0-9A-Fa-f]{2}", q):
        sql += "UPPER(c.sid_hex) = ?"
        params.append(q.upper())
    else:
        sql += "(UPPER(c.op_code) LIKE ? OR UPPER(c.name_en) LIKE ?)"
        params.extend([f"%{q.upper()}%", f"%{q.upper()}%"])
    if args.ev is not None:
        sql += " AND c.ev_id = ?"
        params.append(args.ev)
    if args.family is not None:
        sql += " AND c.family_id = ?"
        params.append(args.family)
    sql += " ORDER BY c.ev_id, c.op_code, c.cmd_idx LIMIT ?"
    params.append(args.limit)
    return _fetchall_rows(conn, sql, params)


def _query_repro(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    sql = (
        "SELECT r.source_csv, r.source_pn, r.target_pn, r.dat_file, r.script_ini, "
        "r.description, r.dat_exists, r.dat_size "
        "FROM repro_fts f JOIN repro_entries r ON r.id = f.rowid "
        "WHERE repro_fts MATCH ? "
        "GROUP BY r.target_pn, r.dat_file, r.description LIMIT ?"
    )
    return _fetchall_rows(conn, sql, [_fts_quote(args.query), args.limit])


def _query_vehicle(conn: sqlite3.Connection, args: argparse.Namespace) -> list[sqlite3.Row]:
    q = args.query.strip().upper()
    return _fetchall_rows(
        conn,
        "SELECT type_name, diag_code, release_year, market, country, prod_code "
        "FROM vehicles WHERE UPPER(type_name) LIKE ? OR UPPER(diag_code) LIKE ? "
        "ORDER BY type_name, release_year, diag_code LIMIT ?",
        [f"%{q}%", f"%{q}%", args.limit],
    )


_QUERY_HANDLERS: dict[
    str, Callable[[sqlite3.Connection, argparse.Namespace], list[sqlite3.Row]]
] = {
    "stats": _query_stats,
    "did": _query_did,
    "monitor": _query_monitor,
    "dtc": _query_dtc,
    "atws": _query_atws,
    "commands": _query_commands,
    "repro": _query_repro,
    "vehicle": _query_vehicle,
}


def main(argv: list[str] | None = None) -> int:
    default_db = Path(os.environ.get("CONSULT_KB_PATH", str(DEFAULT_DB_PATH)))
    args = _build_parser(default_db).parse_args(argv)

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
        rows = _QUERY_HANDLERS[args.cmd](conn, args)
        _emit_rows(rows, as_json=args.json)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
