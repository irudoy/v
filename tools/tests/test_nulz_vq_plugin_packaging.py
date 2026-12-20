"""Packaging and data-pack tests for split ``data/rom-defs/*.romdef.json`` inside ``nulz-plugin-vq``."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib
import zipfile

import pytest

from tools.mapkit import build_rom_defs
from tools.nulz_vq_plugin import build_plugin_zip, data_pack


ROOT = Path(__file__).resolve().parents[2]
DEFS = ROOT / "defs"


def _minimal_rom_entry(xmlid: str, tables=None, *, inherits: str | None = None) -> dict:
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
    return entry


def test_plugin_zip_splits_rom_defs_and_data_pack_loads_zip_dir_and_legacy(tmp_path):
    summary = build_plugin_zip.build_plugin_archive(
        output_dir=tmp_path / "dist",
        repo_root=ROOT,
    )
    assert summary.file_count <= build_plugin_zip.MAX_ZIP_MEMBERS
    assert summary.uncompressed_bytes <= build_plugin_zip.MAX_ZIP_UNCOMPRESSED_BYTES

    tracked_doc = json.loads((DEFS / "vq-rom-defs.json").read_text(encoding="utf-8"))
    with zipfile.ZipFile(summary.zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "data/vq-rom-defs.json" not in names
        romdef_members = sorted(
            n for n in names if n.startswith("data/rom-defs/") and n.endswith(".romdef.json")
        )
        assert "data/rom-defs/7mfk.romdef.json" in romdef_members
        assert "data/rom-defs/1nd.romdef.json" in romdef_members
        assert ("data/rom-defs/supersessions.romdef.json" in romdef_members) == bool(
            tracked_doc.get("supersessions")
        )
        pack_toml = tomllib.loads(zf.read("data/pack.toml").decode("utf-8"))
        assert pack_toml["pack"]["rom_defs"] == "rom-defs"

    # 1. Load directly from the split .zip archive via VqDataPack.
    zip_pack = data_pack.load_data_pack_from_zip(summary.zip_path)
    assert zip_pack.has_rom_defs is True
    assert zip_pack.zip_rom_defs_member == ""
    assert len(zip_pack.zip_rom_defs_members) >= 20
    merged_from_zip = zip_pack.load_rom_defs()
    assert merged_from_zip is not None

    # 2. Extract data/ to disk and load via VqDataPack directory loader.
    extract_dir = tmp_path / "extracted"
    with zipfile.ZipFile(summary.zip_path, "r") as zf:
        zf.extractall(extract_dir)
    dir_pack = data_pack.load_data_pack(extract_dir / "data")
    assert dir_pack.has_rom_defs is True
    merged_from_dir = dir_pack.load_rom_defs()
    assert merged_from_dir == merged_from_zip
    assert json.loads(dir_pack.load_rom_defs_bytes().decode("utf-8")) == merged_from_zip

    # 3. Compare resolved ROMs & supersessions against tracked defs/vq-rom-defs.json.
    assert build_rom_defs.resolve_pack_roms(merged_from_zip) == build_rom_defs.resolve_pack_roms(tracked_doc)
    assert merged_from_zip["supersessions"] == tracked_doc["supersessions"]

    # 4. Non-empty supersessions emit data/rom-defs/supersessions.romdef.json and round-trip.
    synth_defs = tmp_path / "synth-rom-defs.json"
    synth_defs.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_by": "test",
                "roms": [_minimal_rom_entry("BASE1", tables=[]), _minimal_rom_entry("SIB1", inherits="BASE1")],
                "supersessions": {"OLD1": {"source": "OLD1", "target": "BASE1"}},
            }
        ),
        encoding="utf-8",
    )
    split_entries = dict(build_plugin_zip._split_rom_defs(synth_defs, repo_root=tmp_path))
    assert set(split_entries) == {
        "data/rom-defs/base1.romdef.json",
        "data/rom-defs/supersessions.romdef.json",
    }
    sup_doc = json.loads(split_entries["data/rom-defs/supersessions.romdef.json"].decode("utf-8"))
    assert sup_doc["supersessions"] == {"OLD1": {"source": "OLD1", "target": "BASE1"}}

    # 5. Legacy single-file pack (both disk and zip) still loads cleanly.
    repo_pack = data_pack.load_data_pack(ROOT)
    assert repo_pack.has_rom_defs is True
    assert repo_pack.load_rom_defs() == tracked_doc

    legacy_zip = tmp_path / "legacy.zip"
    with zipfile.ZipFile(legacy_zip, "w") as zf:
        zf.writestr("data/pack.toml", '[pack]\nid = "nulz.vq"\nrom_defs = "vq-rom-defs.json"\n')
        zf.writestr(
            "data/vq-rom-defs.json",
            json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("TEST", tables=[])]}),
        )
    legacy_pack = data_pack.load_data_pack_from_zip(legacy_zip)
    assert legacy_pack.has_rom_defs is True
    assert legacy_pack.zip_rom_defs_member == "data/vq-rom-defs.json"
    assert legacy_pack.zip_rom_defs_members == ()
    assert legacy_pack.load_rom_defs()["roms"][0]["rom_id"]["xmlid"] == "TEST"


def test_data_pack_zip_handles_directory_entries_appledouble_and_path_traversal(tmp_path):
    # Directory entry "data/rom-defs/" and AppleDouble "._*" must not break or shadow split loading.
    zpath = tmp_path / "split_with_dir_entry.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("data/pack.toml", '[pack]\nid = "nulz.vq"\nrom_defs = "./rom-defs/"\n')
        zf.writestr("data/rom-defs/", b"")
        zf.writestr("data/rom-defs/._a.romdef.json", b"not json")
        zf.writestr("__MACOSX/data/rom-defs/a.romdef.json", b"not json")
        zf.writestr(
            "data/rom-defs/a.romdef.json",
            json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("A1", tables=[])]}),
        )
    pack = data_pack.load_data_pack_from_zip(zpath)
    assert pack.zip_rom_defs_member == ""
    assert pack.zip_rom_defs_members == ("data/rom-defs/a.romdef.json",)
    assert pack.load_rom_defs()["roms"][0]["rom_id"]["xmlid"] == "A1"

    # Path traversal in pack.toml rom_defs fails closed.
    bad_zip = tmp_path / "traversal.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("data/pack.toml", '[pack]\nid = "nulz.vq"\nrom_defs = "../escape"\n')
        zf.writestr("escape/a.romdef.json", json.dumps({"schema_version": 1, "roms": []}))
    with pytest.raises(ValueError, match="invalid relative data-pack path"):
        data_pack.load_data_pack_from_zip(bad_zip)


def test_data_pack_directory_skips_symlinks_and_appledouble_and_fails_closed_on_bad_docs(tmp_path):
    romdefs = tmp_path / "rom-defs"
    romdefs.mkdir()
    (romdefs / "a.romdef.json").write_text(
        json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("A1", tables=[])]}),
        encoding="utf-8",
    )
    (romdefs / "._a.romdef.json").write_text("garbage", encoding="utf-8")
    outside = tmp_path / "outside.romdef.json"
    outside.write_text(
        json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("OUT", tables=[])]}),
        encoding="utf-8",
    )
    (romdefs / "link.romdef.json").symlink_to(outside)

    pack = data_pack.load_data_pack(tmp_path)
    loaded = pack.load_rom_defs()
    assert [r["rom_id"]["xmlid"] for r in loaded["roms"]] == ["A1"]

    # Non-dict root fails closed.
    bad_root_dir = tmp_path / "bad-root"
    (bad_root_dir / "rom-defs").mkdir(parents=True)
    (bad_root_dir / "rom-defs" / "bad.romdef.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="root must be a JSON object"):
        data_pack.load_data_pack(bad_root_dir).load_rom_defs()

    # Wrong or boolean schema_version fails closed.
    for bad_ver in (True, 2, None):
        bad_ver_dir = tmp_path / f"bad-ver-{bad_ver}"
        (bad_ver_dir / "rom-defs").mkdir(parents=True)
        (bad_ver_dir / "rom-defs" / "a.romdef.json").write_text(
            json.dumps({"schema_version": bad_ver, "roms": []}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="unsupported schema_version"):
            data_pack.load_data_pack(bad_ver_dir).load_rom_defs()

    # Duplicate normalized rom_id.xmlid across split files fails closed.
    dup_dir = tmp_path / "dup-xmlid"
    (dup_dir / "rom-defs").mkdir(parents=True)
    (dup_dir / "rom-defs" / "a.romdef.json").write_text(
        json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("JK08A", tables=[])]}),
        encoding="utf-8",
    )
    (dup_dir / "rom-defs" / "b.romdef.json").write_text(
        json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("jk08a", tables=[])]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate ROM definition"):
        data_pack.load_data_pack(dup_dir).load_rom_defs()
