"""Contract tests for A1 JSON table deduplication and A2 per-layout RomRaider XML."""

from __future__ import annotations

import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from tools.mapkit import build_rom_defs, emit_def


ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"


def _minimal_rom_entry(
    xmlid: str,
    tables=None,
    *,
    inherits: str | None = None,
    live_tuning=None,
) -> dict:
    entry: dict = {
        "rom_id": {
            "xmlid": xmlid,
            "internal_id_address": 0x8205,
            "internal_id_string": xmlid,
            "file_size": 0x100000,
        },
        "checksum_layout": {"key": f"layout_{xmlid}"},
    }
    if tables is not None:
        entry["tables"] = tables
    if inherits is not None:
        entry["inherits_tables_from"] = inherits
    if live_tuning is not None:
        entry["live_tuning"] = live_tuning
    return entry


def test_resolve_pack_roms_resolves_single_hop_and_preserves_sibling_metadata():
    base_tables = [{"id": "0x08000:Test", "type": "1D", "name": "Test", "address": 0x8000}]
    doc = {
        "schema_version": 1,
        "roms": [
            _minimal_rom_entry("BASE1", tables=base_tables, live_tuning={"protocol": "vq_ramtune_v1"}),
            _minimal_rom_entry("SIB1", inherits="BASE1", live_tuning={"protocol": "vq_ramtune_v1", "pool_size": 1024}),
        ],
    }
    resolved = build_rom_defs.resolve_pack_roms(doc)
    assert set(resolved) == {"BASE1", "SIB1"}
    assert resolved["SIB1"]["tables"] == base_tables
    assert "inherits_tables_from" not in resolved["SIB1"]
    assert resolved["SIB1"]["rom_id"]["xmlid"] == "SIB1"
    assert resolved["SIB1"]["checksum_layout"] == {"key": "layout_SIB1"}
    assert resolved["SIB1"]["live_tuning"] == {"protocol": "vq_ramtune_v1", "pool_size": 1024}


@pytest.mark.parametrize(
    ("roms", "match"),
    [
        ([_minimal_rom_entry("SIB", inherits="MISSING")], "unknown base"),
        ([_minimal_rom_entry("SELF", inherits="SELF")], "inherit tables from itself"),
        (
            [
                _minimal_rom_entry("A", tables=[]),
                _minimal_rom_entry("B", inherits="A"),
                _minimal_rom_entry("C", inherits="B"),
            ],
            "itself declares 'inherits_tables_from'",
        ),
        (
            [
                _minimal_rom_entry("A", tables=[{"id": "t"}]),
                _minimal_rom_entry("B", tables=[{"id": "t"}], inherits="A"),
            ],
            "cannot specify both 'inherits_tables_from'",
        ),
        (
            [
                _minimal_rom_entry("A", tables=[]),
                _minimal_rom_entry("B", tables="bad", inherits="A"),
            ],
            "must be a list",
        ),
    ],
)
def test_resolve_pack_roms_fails_closed(roms, match):
    with pytest.raises(ValueError, match=match):
        build_rom_defs.resolve_pack_roms({"schema_version": 1, "roms": roms})


def test_resolve_xml_rom_enforces_real_romraider_same_document_rules(tmp_path):
    layout_xml = tmp_path / "BASE.xml"
    layout_xml.write_text(
        "<roms>\n"
        "  <rom>\n"
        "    <romid><xmlid>BASE</xmlid></romid>\n"
        '    <checksum type="alt2" start="0x8200" end="0x10000" sumloc="0x9000" xorloc="0x9004"/>\n'
        '    <table type="1D" name="Scalar" storageaddress="0x8500"/>\n'
        "  </rom>\n"
        '  <rom base="BASE">\n'
        "    <romid><xmlid>SIB</xmlid></romid>\n"
        "  </rom>\n"
        "</roms>\n",
        encoding="utf-8",
    )
    resolved_base = emit_def.resolve_xml_rom(layout_xml)
    assert resolved_base.findtext("./romid/xmlid") == "BASE"

    resolved_sib = emit_def.resolve_xml_rom(layout_xml, xmlid="SIB")
    assert resolved_sib.findtext("./romid/xmlid") == "SIB"
    assert len(resolved_sib.findall("./checksum")) == 1
    assert [t.get("name") for t in resolved_sib.findall("./table")] == ["Scalar"]

    # Child <checksum> inside <rom base="..."> is forbidden (RomRaider appends managers).
    bad_cs = tmp_path / "BAD_CS.xml"
    bad_cs.write_text(
        "<roms>"
        "<rom><romid><xmlid>BASE</xmlid></romid></rom>"
        '<rom base="BASE"><romid><xmlid>SIB</xmlid></romid>'
        '<checksum type="alt" start="0x20000" end="0x22000" sumloc="0x20004" xorloc="0x20008"/>'
        "</rom></roms>\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must not declare <checksum>"):
        emit_def.resolve_xml_rom(bad_cs, xmlid="SIB")

    # Child <table> inside <rom base="..."> is forbidden.
    bad_tbl = tmp_path / "BAD_TBL.xml"
    bad_tbl.write_text(
        "<roms>"
        "<rom><romid><xmlid>BASE</xmlid></romid></rom>"
        '<rom base="BASE"><romid><xmlid>SIB</xmlid></romid>'
        '<table type="1D" name="Extra" storageaddress="0x8500"/>'
        "</rom></roms>\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must not declare <table>"):
        emit_def.resolve_xml_rom(bad_tbl, xmlid="SIB")

    # Multi-hop inheritance inside same <roms> fails closed.
    chain_xml = tmp_path / "CHAIN.xml"
    chain_xml.write_text(
        "<roms>"
        "<rom><romid><xmlid>A</xmlid></romid></rom>"
        '<rom base="A"><romid><xmlid>B</xmlid></romid></rom>'
        '<rom base="B"><romid><xmlid>C</xmlid></romid></rom>'
        "</roms>\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="multi-hop"):
        emit_def.resolve_xml_rom(chain_xml, xmlid="C")

    # Cross-file base fails closed (real RomRaider only resolves within one Document).
    orphan = tmp_path / "ORPHAN.xml"
    orphan.write_text(
        '<roms><rom base="BASE"><romid><xmlid>ORPHAN</xmlid></romid></rom></roms>\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="absent from the same <roms> file"):
        emit_def.resolve_xml_rom(orphan, xmlid="ORPHAN")


def test_tracked_compact_json_and_per_layout_xml_inheritance_are_aligned():
    doc = json.loads((DEFS / "vq-rom-defs.json").read_text(encoding="utf-8"))
    raw_by_id = {entry["rom_id"]["xmlid"]: entry for entry in doc["roms"]}
    resolved = build_rom_defs.resolve_pack_roms(doc)

    # Exactly one XML file per layout canonical ROM (no separate sibling XML files).
    xml_stems = sorted(p.stem for p in DEFS.glob("*.xml"))
    assert xml_stems == sorted(emit_def.canonical_xml_targets())

    expected_inherited = {
        "1ND3B": "1ND0A",
        "1PN5B": "1PN5A",
        "1PP9A": "1PN5A",
        "1BU5A": "1BU4A",
        "1WW2A": "1BU4A",
        "1WW3A": "1BU4A",
        "3EV2A": "1WW3B",
        "3EV3A": "1WW3B",
        "1MY3A": "1MY2A",
        "1CA5A": "1CA4A",
        "1NB0B": "1NB0A",
        "1BF2A": "1BF0A",
        "1NH1C": "1NH0C",
        "JK03A": "JK00A",
        "JK03B": "JK00A",
        "1CJ1A": "1CJ0A",
    }

    # Index raw <rom> elements across every per-layout XML file.
    raw_xml_by_id: dict[str, tuple[Path, ET.Element]] = {}
    for xml_path in sorted(DEFS.glob("*.xml")):
        root = ET.parse(xml_path).getroot()
        roms = root.findall("./rom")
        assert roms, xml_path
        in_file = set()
        for rom_el in roms:
            xmlid = (rom_el.findtext("./romid/xmlid") or "").strip()
            assert xmlid and xmlid not in raw_xml_by_id
            raw_xml_by_id[xmlid] = (xml_path, rom_el)
            in_file.add(xmlid)
        for rom_el in roms:
            base = (rom_el.get("base") or "").strip()
            if base:
                assert base in in_file, (xml_path, base)
                assert rom_el.findall("./checksum") == []
                assert rom_el.findall("./table") == []

    assert set(raw_xml_by_id) == set(raw_by_id)

    for sib, base in expected_inherited.items():
        raw_entry = raw_by_id[sib]
        assert raw_entry.get("inherits_tables_from") == base
        assert "tables" not in raw_entry
        assert raw_by_id[base].get("inherits_tables_from") is None
        assert resolved[sib]["tables"] == resolved[base]["tables"]

        sib_path, sib_el = raw_xml_by_id[sib]
        base_path, _ = raw_xml_by_id[base]
        assert sib_path == base_path
        assert sib_el.get("base") == base
        assert sib_el.findall("./table") == []
        assert sib_el.findall("./checksum") == []

    for standalone in ("JK08A", "JK00A", "1ND0A", "JU66B", "1CA4A", "1CJ0A", "1CL0A", "1NH0C", "1UV1B", "1ME3B"):
        assert "inherits_tables_from" not in raw_by_id[standalone]
        assert len(raw_by_id[standalone]["tables"]) > 0
        _, rom_el = raw_xml_by_id[standalone]
        assert rom_el.get("base") is None
        assert len(rom_el.findall("./table")) > 0

    for xmlid, raw_entry in raw_by_id.items():
        _, rom_el = raw_xml_by_id[xmlid]
        assert rom_el.get("base") == raw_entry.get("inherits_tables_from"), xmlid
