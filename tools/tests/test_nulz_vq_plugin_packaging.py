"""Packaging and data-pack tests for split data/rom-defs/*.romdef.json in nulz-plugin-vq."""

from __future__ import annotations

import json
import tomllib
import types
import zipfile
from pathlib import Path
from typing import Any

import pytest
from romcore import rom_defs_pack

from tools.mapkit import build_rom_defs
from tools.nulz_vq_plugin import build_plugin_zip, data_pack

ROOT = Path(__file__).resolve().parents[2]
DEFS = ROOT / "defs"


class _StubModule(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)


def _minimal_rom_entry(xmlid: str, tables=None, *, inherits: str | None = None) -> dict[str, Any]:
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
    return entry


def test_plugin_zip_splits_rom_defs_and_data_pack_loads_zip_dir_and_legacy(tmp_path):
    summary = build_plugin_zip.build_plugin_archive(
        output_dir=tmp_path / "dist",
        repo_root=ROOT,
    )
    assert summary.file_count <= build_plugin_zip.MAX_ZIP_MEMBERS
    assert summary.uncompressed_bytes <= build_plugin_zip.MAX_ZIP_UNCOMPRESSED_BYTES

    tracked_doc = rom_defs_pack.load_pack_document(DEFS / "rom-defs")
    with zipfile.ZipFile(summary.zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "hitachi_flasher/candlelight_isotp.py" not in names
        assert "hitachi_flasher/cli.py" not in names
        assert "hitachi_flasher/__main__.py" not in names
        assert "data/vq-rom-defs.json" not in names
        assert "data/rom-defs/index.json" in names
        for proto_mod in ("__init__.py", "crc16.py", "live_tuning_protocol.py"):
            assert f"vq_protocols/{proto_mod}" in names
            assert (
                zf.read(f"vq_protocols/{proto_mod}")
                == (ROOT / "tools" / "protocols" / proto_mod).read_bytes()
            )
        romdef_members = sorted(
            n for n in names if n.startswith("data/rom-defs/") and n.endswith(".romdef.json")
        )
        assert "data/rom-defs/7mfk.romdef.json" in romdef_members
        assert "data/rom-defs/1nd.romdef.json" in romdef_members
        assert ("data/rom-defs/supersessions.romdef.json" in romdef_members) == bool(
            tracked_doc.get("supersessions")
        )
        pack_toml = tomllib.loads(zf.read("data/pack.toml").decode("utf-8"))
        assert pack_toml["pack"]["id"] == data_pack.VQ_DATA_PACK_ID
        assert pack_toml["pack"]["name"] == data_pack.VQ_DATA_PACK_NAME
        assert pack_toml["pack"]["rom_defs_name"] == data_pack.VQ_ROM_DEFS_NAME
        assert "plugin_id" not in pack_toml["pack"]
        assert "plugin_name" not in pack_toml["pack"]
        assert pack_toml["pack"]["version"] == summary.version
        assert pack_toml["pack"]["rom_defs"] == "rom-defs"

    # 1. Load directly from the sharded .zip archive via VqDataPack.
    zip_pack = data_pack.load_data_pack_from_zip(summary.zip_path)
    assert zip_pack.has_rom_defs is True
    assert zip_pack.display_name == data_pack.VQ_DATA_PACK_NAME
    assert zip_pack.rom_defs_display_name == data_pack.VQ_ROM_DEFS_NAME
    assert zip_pack.rom_defs_source_path() == summary.zip_path.resolve()
    assert zip_pack.zip_rom_defs_member == ""
    assert zip_pack.zip_rom_defs_index_member == "data/rom-defs/index.json"
    assert len(zip_pack.zip_rom_defs_members) >= 20
    merged_from_zip = zip_pack.load_rom_defs()
    assert merged_from_zip is not None

    # 2. Extract data/ to disk and load via VqDataPack directory loader.
    extract_dir = tmp_path / "extracted"
    with zipfile.ZipFile(summary.zip_path, "r") as zf:
        zf.extractall(extract_dir)
    # Bundled hitachi_flasher and vq_protocols must import cleanly without repo tools.*.
    import subprocess
    import sys

    check_proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "import hitachi_flasher, vq_protocols.crc16, vq_protocols.live_tuning_protocol"
            ),
            str(extract_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check_proc.returncode == 0, check_proc.stderr
    for bad_src in (
        "from tools import rom_sources\n",
        "from romcore import rom\n",
        "from patches import build_rom\n",
        "from kb import repo\n",
        "from ..protocols import crc16\n",
    ):
        with pytest.raises(ValueError, match="bundled sample.py"):
            build_plugin_zip._require_self_contained_source("sample.py", bad_src)
    ok_src = (
        '"""Docstring mentioning:\nfrom tools.foo import bar\n"""\n'
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from tools.protocols import live_tuning_protocol\n"
        "from .crc16 import crc16_ccitt_false\n"
    )
    assert build_plugin_zip._require_self_contained_source("sample.py", ok_src) == ok_src.encode()
    dir_pack = data_pack.load_data_pack(extract_dir / "data")
    assert dir_pack.has_rom_defs is True
    assert dir_pack.display_name == data_pack.VQ_DATA_PACK_NAME
    assert dir_pack.rom_defs_display_name == data_pack.VQ_ROM_DEFS_NAME
    assert dir_pack.rom_defs_source_path() == (extract_dir / "data" / "rom-defs").resolve()
    merged_from_dir = dir_pack.load_rom_defs()
    assert merged_from_dir == merged_from_zip
    raw_dir_bytes = dir_pack.load_rom_defs_bytes()
    assert raw_dir_bytes is not None
    assert json.loads(raw_dir_bytes.decode("utf-8")) == merged_from_zip

    # 3. Compare resolved ROMs & supersessions against tracked defs/rom-defs.
    assert build_rom_defs.resolve_pack_roms(merged_from_zip) == build_rom_defs.resolve_pack_roms(
        tracked_doc
    )
    assert merged_from_zip["supersessions"] == tracked_doc["supersessions"]

    # 4. Non-empty supersessions emit data/rom-defs/supersessions.romdef.json and round-trip.
    synth_defs = tmp_path / "synth-rom-defs.json"
    synth_defs.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_by": "test",
                "roms": [
                    _minimal_rom_entry("BASE1", tables=[]),
                    _minimal_rom_entry("SIB1", inherits="BASE1"),
                ],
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
    assert legacy_pack.rom_defs_source_path() is None
    assert legacy_pack.zip_rom_defs_member == "data/vq-rom-defs.json"
    assert legacy_pack.zip_rom_defs_members == ()
    legacy_loaded = legacy_pack.load_rom_defs()
    assert legacy_loaded is not None
    assert legacy_loaded["roms"][0]["rom_id"]["xmlid"] == "TEST"

    # Studio-compatible single-file rom-defs.json inside a zip exposes its zip source path.
    std_zip = tmp_path / "std-rom-defs.zip"
    with zipfile.ZipFile(std_zip, "w") as zf:
        zf.writestr("data/pack.toml", '[pack]\nid = "nulz.vq"\nrom_defs = "rom-defs.json"\n')
        zf.writestr(
            "data/rom-defs.json",
            json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("STD1", tables=[])]}),
        )
    std_pack = data_pack.load_data_pack_from_zip(std_zip)
    assert std_pack.has_rom_defs is True
    assert std_pack.rom_defs_source_path() == std_zip.resolve()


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
    pack_loaded = pack.load_rom_defs()
    assert pack_loaded is not None
    assert pack_loaded["roms"][0]["rom_id"]["xmlid"] == "A1"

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
    assert loaded is not None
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

    # Non-sharded unrelated index.json must not hijack directory or ZIP loading.
    non_sharded_dir = tmp_path / "unrelated-index"
    (non_sharded_dir / "rom-defs").mkdir(parents=True)
    (non_sharded_dir / "rom-defs" / "index.json").write_text(
        json.dumps({"unrelated": True}), encoding="utf-8"
    )
    (non_sharded_dir / "rom-defs" / "a.romdef.json").write_text(
        json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("U1", tables=[])]}),
        encoding="utf-8",
    )
    loaded_u = data_pack.load_data_pack(non_sharded_dir).load_rom_defs()
    assert loaded_u is not None
    assert [r["rom_id"]["xmlid"] for r in loaded_u["roms"]] == ["U1"]

    non_sharded_zip = tmp_path / "unrelated-index.zip"
    with zipfile.ZipFile(non_sharded_zip, "w") as zf:
        zf.writestr("data/rom-defs/index.json", json.dumps({"unrelated": True}))
        zf.writestr(
            "data/rom-defs/a.romdef.json",
            json.dumps({"schema_version": 1, "roms": [_minimal_rom_entry("U2", tables=[])]}),
        )
    loaded_zu = data_pack.load_data_pack_from_zip(non_sharded_zip).load_rom_defs()
    assert loaded_zu is not None
    assert [r["rom_id"]["xmlid"] for r in loaded_zu["roms"]] == ["U2"]


def test_vq_can_frame_decoder_total_fuel_trim_zero_centered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nominal 0x6400 STFT/LTFT wire words must decode to 0.0% total_fuel_trim."""
    import struct
    import sys

    if "nulz" not in sys.modules:
        nulz_pkg = _StubModule("nulz")
        nulz_pkg.__path__ = []
        proto_pkg = _StubModule("nulz.protocols")
        proto_pkg.__path__ = []
        uds_mod = _StubModule("nulz.protocols.uds")
        sdk_mod = _StubModule("nulz.sdk")
        tr_pkg = _StubModule("nulz.transport")
        tr_pkg.__path__ = []
        isotp_mod = _StubModule("nulz.transport.isotp")
        isotp_mod.IsoTpTimeoutError = type("IsoTpTimeoutError", (Exception,), {})
        for attr in ("UDS_DDDI_DEFAULT_ID", "UDS_DEFAULT_RX_ID", "UDS_DEFAULT_TX_ID"):
            setattr(uds_mod, attr, 0)
        uds_mod.UDS_STANDARD_INFO_DIDS = ()
        _stub_base = type("_Stub", (), {"__init__": lambda self, *a, **kw: None})
        for cls_name in ("UdsDidSpec", "UdsProtocol", "UdsSession"):
            setattr(uds_mod, cls_name, type(cls_name, (_stub_base,), {}))
        for cls_name in (
            "DtcEntry",
            "EcuInfo",
            "IsoTpRequestClient",
            "NegativeResponseError",
            "ProtocolCapabilities",
            "ProtocolError",
            "ProtocolParameter",
            "ProtocolProvider",
            "ProtocolSample",
            "ProtocolSession",
            "TransportConnection",
            "TransportError",
        ):
            setattr(sdk_mod, cls_name, type(cls_name, (_stub_base,), {}))
        sdk_mod.decode_j2012_dtc = lambda *a, **kw: ""
        nulz_pkg.protocols = proto_pkg
        nulz_pkg.sdk = sdk_mod
        nulz_pkg.transport = tr_pkg
        proto_pkg.uds = uds_mod
        tr_pkg.isotp = isotp_mod
        for mod_name, mod in (
            ("nulz", nulz_pkg),
            ("nulz.protocols", proto_pkg),
            ("nulz.protocols.uds", uds_mod),
            ("nulz.sdk", sdk_mod),
            ("nulz.transport", tr_pkg),
            ("nulz.transport.isotp", isotp_mod),
        ):
            monkeypatch.setitem(sys.modules, mod_name, mod)
        monkeypatch.delitem(sys.modules, "tools.nulz_vq_plugin.protocols", raising=False)

    from tools.nulz_vq_plugin.protocols import VqCanFrameDecoder

    decoder = VqCanFrameDecoder()
    # Frame 6 (0x6F6): maf_b1, maf_b2, stft_b1_raw, stft_b2_raw
    # Frame 7 (0x6F7): iat, oil, batt, rl_reason, ltft_b1_raw, ltft_b2_raw
    out = decoder.decode_frame(0x6F6, struct.pack(">HHHH", 0, 0, 0x6400, 0x6400))
    assert out is not None
    assert out["stft_b1"] == pytest.approx(0.0, abs=1e-4)
    assert out["stft_b2"] == pytest.approx(0.0, abs=1e-4)

    out = decoder.decode_frame(0x6F7, struct.pack(">BBBBHH", 0x50, 0x50, 0xAA, 0, 0x6400, 0x6400))
    assert out is not None
    assert out["ltft_b1"] == pytest.approx(0.0, abs=1e-4)
    assert out["ltft_b2"] == pytest.approx(0.0, abs=1e-4)
    assert out["total_fuel_trim_b1_pct"] == pytest.approx(0.0, abs=1e-4)
    assert out["total_fuel_trim_b2_pct"] == pytest.approx(0.0, abs=1e-4)

    # Non-zero positive trims: +3.0% STFT1 + +2.796875% LTFT1 -> +5.796875%
    decoder.decode_frame(0x6F6, struct.pack(">HHHH", 0, 0, 0x6700, 0x6500))
    out2 = decoder.decode_frame(0x6F7, struct.pack(">BBBBHH", 0x50, 0x50, 0xAA, 0, 0x66CC, 0x65B3))
    assert out2 is not None
    assert out2["total_fuel_trim_b1_pct"] == pytest.approx(3.0 + (0x66CC / 256.0 - 100.0), abs=1e-4)
    assert out2["total_fuel_trim_b2_pct"] == pytest.approx(1.0 + (0x65B3 / 256.0 - 100.0), abs=1e-4)
