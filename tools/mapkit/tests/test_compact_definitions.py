"""Contract tests for JSON table deduplication across exact-code siblings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from romcore import rom_defs_pack

from tools.mapkit import build_rom_defs

ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"


def _minimal_rom_entry(
    xmlid: str,
    tables=None,
    *,
    inherits: str | None = None,
    live_tuning=None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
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
            _minimal_rom_entry(
                "BASE1", tables=base_tables, live_tuning={"protocol": "vq_ramtune_v1"}
            ),
            _minimal_rom_entry(
                "SIB1",
                inherits="BASE1",
                live_tuning={"protocol": "vq_ramtune_v1", "pool_size": 1024},
            ),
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
        json.dumps(
            {
                "schema_version": 1,
                "roms": [
                    _minimal_rom_entry(
                        "BASE1",
                        tables=[
                            {"id": "0x08000:Test", "type": "1D", "name": "Test", "address": 0x8000}
                        ],
                    ),
                    _minimal_rom_entry("SIB1", inherits="BASE1"),
                ],
            }
        ),
        encoding="utf-8",
    )
    loaded = rom_defs_pack.load_resolved_pack(pack_path)
    assert isinstance(loaded["SIB1"]["tables"], tuple)
    with pytest.raises(TypeError):
        cast("Any", loaded)["NEW"] = {}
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
    doc = rom_defs_pack.load_pack_document(DEFS / "rom-defs")
    raw_by_id = {entry["rom_id"]["xmlid"]: entry for entry in doc["roms"]}
    resolved = rom_defs_pack.load_resolved_pack(DEFS / "rom-defs")

    assert list(DEFS.glob("*.xml")) == []
    assert not (DEFS / "vq-rom-defs.json").exists()
    assert (DEFS / "rom-defs" / "index.json").is_file()

    expected_inherited = {
        "1ND3B": "1ND0A",
        "JU66B": "1ND0A",
        "1PN5B": "1PN5A",
        "1PP9A": "1PN5A",
        "1BU5A": "1BU4A",
        "1WW2A": "1BU4A",
        "1WW3A": "1BU4A",
        "3EV2A": "1WW3B",
        "3EV3A": "1WW3B",
        "1MY3A": "1MY2A",
        "1CA5A": "1CA4A",
        "1CJ0A": "1CA4A",
        "1CJ1A": "1CA4A",
        "1CL0A": "1CA4A",
        "1NB0B": "1NB0A",
        "1BF2A": "1BF0A",
        "1NH1C": "1NH0C",
        "1UV1B": "1NH0C",
        "JK00A": "JK08A",
        "JK03A": "JK08A",
        "JK03B": "JK08A",
    }

    for sib, base in expected_inherited.items():
        raw_entry = raw_by_id[sib]
        assert raw_entry.get("inherits_tables_from") == base
        assert "tables" not in raw_entry
        assert raw_by_id[base].get("inherits_tables_from") is None
        assert resolved[sib]["tables"] == resolved[base]["tables"]

    standalone_bases = [
        entry["rom_id"]["xmlid"] for entry in doc["roms"] if "inherits_tables_from" not in entry
    ]
    assert len(standalone_bases) == 34
    for standalone in (
        "JK08A",
        "1ND0A",
        "1CA4A",
        "1NH0C",
        "1ME3B",
    ):
        assert "inherits_tables_from" not in raw_by_id[standalone]
        assert len(raw_by_id[standalone]["tables"]) > 0


def test_sharded_pack_lazy_loading_check_stale_and_single_layout_isolation(tmp_path):
    pack_doc = {
        "schema_version": 1,
        "generated_by": "test",
        "roms": [
            _minimal_rom_entry(
                "BASEA",
                tables=[{"id": "0x08000:A", "type": "1D", "name": "A", "address": 0x8000}],
            ),
            _minimal_rom_entry("SIBA", inherits="BASEA"),
            _minimal_rom_entry(
                "BASEB",
                tables=[{"id": "0x09000:B", "type": "1D", "name": "B", "address": 0x9000}],
            ),
        ],
        "supersessions": {"OLDA": {"source": "OLDA", "target": "BASEA"}},
    }
    files = build_rom_defs.build_sharded_pack(pack_doc, homology_path=tmp_path / "none.toml")
    out_dir = tmp_path / "rom-defs"
    written, _total = build_rom_defs.write_sharded_pack(out_dir, files)
    assert written == len(files)
    assert build_rom_defs.check_sharded_pack(out_dir, files) == []

    # Lazy loading: deleting an untouched shard does not break loading a ROM in another shard.
    (out_dir / "baseb.romdef.json").unlink()
    lazy_pack = rom_defs_pack.load_resolved_pack(out_dir)
    assert "SIBA" in lazy_pack and "BASEB" in lazy_pack
    assert lazy_pack["SIBA"]["tables"][0]["name"] == "A"
    with pytest.raises(FileNotFoundError, match="baseb.romdef.json"):
        _ = lazy_pack["BASEB"]

    # Restore and verify stale-shard detection and pruning.
    build_rom_defs.write_sharded_pack(out_dir, files)
    (out_dir / "obsolete.romdef.json").write_text("{}", encoding="utf-8")
    failures = build_rom_defs.check_sharded_pack(out_dir, files)
    assert any("stale file obsolete.romdef.json" in item for item in failures)
    written_prune, _ = build_rom_defs.write_sharded_pack(out_dir, files)
    assert written_prune == 0
    assert not (out_dir / "obsolete.romdef.json").exists()
    assert build_rom_defs.check_sharded_pack(out_dir, files) == []

    # Single-layout edit isolation: modifying BASEB tables changes ONLY baseb.romdef.json.
    pack_doc["roms"][2]["tables"][0]["name"] = "B-updated"
    files_v2 = build_rom_defs.build_sharded_pack(pack_doc, homology_path=tmp_path / "none.toml")
    changed_files = sorted(k for k in files_v2 if files_v2[k] != files.get(k))
    assert changed_files == ["baseb.romdef.json"]
    written_v2, _ = build_rom_defs.write_sharded_pack(out_dir, files_v2)
    assert written_v2 == 1
    assert rom_defs_pack.load_resolved_pack(out_dir)["BASEB"]["tables"][0]["name"] == "B-updated"
    assert rom_defs_pack.load_supersessions(out_dir) == {
        "OLDA": {"source": "OLDA", "target": "BASEA"}
    }

    # Supersessions file with wrong schema_version or forbidden 'roms' fails closed.
    (out_dir / "supersessions.romdef.json").write_text(
        json.dumps({"schema_version": True, "supersessions": {}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unsupported definition pack schema_version"):
        rom_defs_pack.load_supersessions(out_dir)

    (out_dir / "supersessions.romdef.json").write_text(
        json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("BAD", tables=[])]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must not declare 'roms'"):
        rom_defs_pack.load_pack_document(out_dir)
