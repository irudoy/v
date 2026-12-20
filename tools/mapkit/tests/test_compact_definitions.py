"""Contract tests for JSON table deduplication across exact-code siblings."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.mapkit import build_rom_defs, rom_defs_pack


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


def test_resolve_pack_roms_isolates_sibling_and_caller_state():
    base_tables = [{"id": "0x08000:Test", "type": "1D", "name": "Test", "address": 0x8000}]
    doc = {
        "schema_version": 1,
        "roms": [
            _minimal_rom_entry("BASE1", tables=base_tables),
            _minimal_rom_entry("SIB1", inherits="BASE1"),
        ],
    }
    resolved = build_rom_defs.resolve_pack_roms(doc)
    resolved["SIB1"]["tables"][0]["name"] = "Mutated"
    resolved["SIB1"]["tables"].append({"id": "extra"})
    assert resolved["BASE1"]["tables"] == [
        {"id": "0x08000:Test", "type": "1D", "name": "Test", "address": 0x8000}
    ]
    assert base_tables[0]["name"] == "Test"


def test_load_resolved_pack_returns_frozen_read_only_cache(tmp_path):
    pack_path = tmp_path / "pack.json"
    pack_path.write_text(
        json.dumps({
            "schema_version": 1,
            "roms": [
                _minimal_rom_entry(
                    "BASE1",
                    tables=[{"id": "0x08000:Test", "type": "1D", "name": "Test", "address": 0x8000}],
                ),
                _minimal_rom_entry("SIB1", inherits="BASE1"),
            ],
        }),
        encoding="utf-8",
    )
    loaded = rom_defs_pack.load_resolved_pack(pack_path)
    assert isinstance(loaded["SIB1"]["tables"], tuple)
    with pytest.raises(TypeError):
        loaded["NEW"] = {}
    with pytest.raises(TypeError):
        loaded["SIB1"]["tables"][0]["name"] = "Mutated"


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


def test_tracked_compact_json_inheritance():
    doc = json.loads((DEFS / "vq-rom-defs.json").read_text(encoding="utf-8"))
    raw_by_id = {entry["rom_id"]["xmlid"]: entry for entry in doc["roms"]}
    resolved = build_rom_defs.resolve_pack_roms(doc)

    assert list(DEFS.glob("*.xml")) == []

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

    for sib, base in expected_inherited.items():
        raw_entry = raw_by_id[sib]
        assert raw_entry.get("inherits_tables_from") == base
        assert "tables" not in raw_entry
        assert raw_by_id[base].get("inherits_tables_from") is None
        assert resolved[sib]["tables"] == resolved[base]["tables"]

    for standalone in ("JK08A", "JK00A", "1ND0A", "JU66B", "1CA4A", "1CJ0A", "1CL0A", "1NH0C", "1UV1B", "1ME3B"):
        assert "inherits_tables_from" not in raw_by_id[standalone]
        assert len(raw_by_id[standalone]["tables"]) > 0
