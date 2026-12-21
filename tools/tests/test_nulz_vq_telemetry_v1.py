"""Tests for declarative vq-telemetry-def.json, VqCanFrameDecoder, and Dynamic Watch."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
import struct
import sys

import pytest

from nulz_telemetry import compute_wire_crc16, load_telemetry_def
from tools.logs import build_telemetry_def, telemetry_model
from tools.nulz_vq_plugin import build_plugin_zip, data_pack
from tools.tests.test_nulz_vq_dtc import _install_nulz_diag_stubs

ROOT = Path(__file__).resolve().parents[2]
WIRE_SCHEMA_PATH = ROOT / "patches" / "can-telemetry-schema.json"
TELEMETRY_DEF_PATH = ROOT / "defs" / "telemetry" / "vq-telemetry-def.json"


def _load_plugin_telemetry_modules(monkeypatch: pytest.MonkeyPatch):
    _install_nulz_diag_stubs(monkeypatch)
    for mod_name in (
        "tools.nulz_vq_plugin.watch",
        "tools.nulz_vq_plugin.protocols",
    ):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    watch = importlib.import_module("tools.nulz_vq_plugin.watch")
    protocols = importlib.import_module("tools.nulz_vq_plugin.protocols")
    return watch, protocols


def test_wire_schema_has_no_dead_tk_fields_and_preserves_crc16() -> None:
    wire = json.loads(WIRE_SCHEMA_PATH.read_text(encoding="utf-8"))
    assert int(wire["schema_crc16"], 0) == 0x94E7
    dead_keys = {"feed", "order", "panel", "panel_label"}
    for fld in wire["fields"]:
        dash = fld.get("dashboard")
        if isinstance(dash, dict):
            assert not (set(dash) & dead_keys), f"{fld['name']} still has dead Tk keys: {dash}"

    # Generated vq-telemetry-def.json is up to date and preserves wire CRC 0x94E7.
    rendered = build_telemetry_def.render_json()
    assert TELEMETRY_DEF_PATH.read_text(encoding="utf-8") == rendered
    tdef = load_telemetry_def(TELEMETRY_DEF_PATH)
    assert compute_wire_crc16(tdef) == 0x94E7
    by_key = {ch.key: ch for ch in tdef.all_channel_defs()}
    assert "active_map_slot" in by_key["active_map_index"].semantics
    assert "selected_map" in by_key


def test_vq_can_frame_decoder_all_derived_channels_and_enums(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _watch, protocols = _load_plugin_telemetry_modules(monkeypatch)
    decoder = protocols.VqCanFrameDecoder()
    assert decoder.expected_identity == (3, 0x94E7)

    # Frame 8 (health): protocol_version=3, schema_crc16=0x94E7
    f8 = struct.pack(">BHBBBBB", 3, 0x94E7, 0, 0, 0, 0, 0)
    out8 = decoder.decode_frame(0x6F8, f8, timestamp=1.0)
    assert out8 is not None
    assert decoder.schema_verified is True

    # Frame 1: fuel_inhibit_mask = 0x05 (CYLINDER_1 | CYLINDER_3)
    f1 = struct.pack(">HHBBBB", 500, 1000, 128, 0x05, 2, 0x03)
    out1 = decoder.decode_frame(0x6F1, f1, timestamp=1.01)
    assert out1 is not None
    assert out1["fuel_inhibit_mask"] == "CYLINDER_1 | CYLINDER_3"

    # Frame 2: injection_0 = 6.0 ms (600), injection_1 = 6.4 ms (640),
    # knock_surface_state = 0x40 (HIGH_DETONATION), rolling_launch_phase = 1 (ACTIVE)
    f2 = struct.pack(">HHHBB", 600, 640, 100, 0x40, 1)
    out2 = decoder.decode_frame(0x6F2, f2, timestamp=1.02)
    assert out2 is not None
    assert out2["injection_average_ms"] == pytest.approx(6.2)
    assert out2["knock_surface_state"] == "HIGH_DETONATION"
    assert out2["rolling_launch_phase"] == "ACTIVE"

    # Frame 3: measured_afr_b1=14.7 (7350), b2=14.0 (7000), af_state_factor=1.0 (16384),
    # alpha_n_flow=10, active_map_index=2 (0-based -> selected_map=3)
    f3 = struct.pack(">HHHBB", 7350, 7000, 16384, 10, 2)
    out3 = decoder.decode_frame(0x6F3, f3, timestamp=1.03)
    assert out3 is not None
    assert out3["active_map_index"] == pytest.approx(2.0)
    assert out3["selected_map"] == pytest.approx(3.0)
    assert out3["target_afr"] == pytest.approx(14.7)
    assert out3["lambda_error_b1_pct"] == pytest.approx(0.0, abs=1e-6)
    assert out3["lambda_error_b2_pct"] == pytest.approx(((14.0 / 14.7) - 1.0) * 100.0, abs=1e-4)

    # Frame 6 & 7: wire nominal 0x6400 (100% -> 0.0% centered) for STFT & LTFT -> total_fuel_trim == 0.0%
    f6 = struct.pack(">HHhh", 1000, 1000, 0x6400, 0x6400)
    f7 = struct.pack(">BBBBhh", 70, 130, 175, 0, 0x6400, 0x6400)
    decoder.decode_frame(0x6F6, f6, timestamp=1.04)
    out7 = decoder.decode_frame(0x6F7, f7, timestamp=1.05)
    assert out7 is not None
    assert out7["total_fuel_trim_b1_pct"] == pytest.approx(0.0, abs=1e-6)
    assert out7["total_fuel_trim_b2_pct"] == pytest.approx(0.0, abs=1e-6)

    # Stock 0x180: RPM = 6000 (48000 raw) -> idc_b1_pct = 6.0 * 6000 / 1200 = 30.0%
    out_rpm = decoder.decode_frame(0x180, struct.pack(">H", 6000 * 8) + bytes(6), timestamp=1.06)
    assert out_rpm is not None
    assert out_rpm["idc_b1_pct"] == pytest.approx(30.0)
    assert out_rpm["idc_b2_pct"] == pytest.approx(32.0)

    # Wheel speeds 0x284/0x285 -> rear_wheel_slip_pct = ((110 - 100) / 100) * 100 = 10%
    decoder.decode_frame(0x284, struct.pack(">HHH", 20000, 20000, 10000), timestamp=1.07)
    out_ws = decoder.decode_frame(0x285, struct.pack(">HH", 22000, 22000), timestamp=1.08)
    assert out_ws is not None
    assert out_ws["rear_wheel_slip_pct"] == pytest.approx(10.0, abs=1e-4)

    # Speed ramp on 0x280 -> longitudinal_g > 0
    decoder.decode_frame(0x280, struct.pack(">HHH", 0, 0, 5000), timestamp=2.0)
    out_vss = decoder.decode_frame(0x280, struct.pack(">HHH", 0, 0, 5353), timestamp=2.1)
    assert out_vss is not None
    assert out_vss["longitudinal_g"] == pytest.approx(1.0, abs=0.05)


def test_vq_dynamic_watch_provider_decodes_engineering_values_and_echo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch, protocols = _load_plugin_telemetry_modules(monkeypatch)
    provider = watch.VqDynamicWatchProvider()
    catalog = provider.catalog_for({"layout": "7mfk"})
    assert catalog is not None
    assert provider.catalog_for({"rom_id": "JK08A"}) is not None
    assert provider.catalog_for({"layout": "1me3b"}) is None
    assert provider.catalog_for({"rom_id": "1ME3B"}) is None
    calc_load = catalog.get("calculated_load")
    assert calc_load is not None
    assert calc_load.read_safety == "safe"

    plan = provider.plan([calc_load], divider=2)
    assert plan.generation == 1
    assert plan.bytes_used == 1

    sent: list[tuple[int, bytes]] = []

    class _FakeConn:
        def send_frame(self, can_id: int, payload: bytes) -> None:
            sent.append((can_id, bytes(payload)))

    st = provider.apply(_FakeConn(), plan)
    assert st.active is True
    assert st.confirmed is False
    assert len(sent) == 2  # WATCH_SLOT + WATCH_COMMIT on 0x6FF
    assert all(cid == 0x6FF and len(p) == 8 for cid, p in sent)

    decoder = protocols.VqCanFrameDecoder(watch_provider=provider)
    # 0x6F8 echoes watch_state = (0 << 6) | 1 -> confirmed
    decoder.decode_frame(0x6F8, struct.pack(">BHBBBBB", 3, 0x94E7, 0, 0, 0, 1, 0), timestamp=1.0)
    assert provider.status().confirmed is True

    # 0x6F9 payload: header = gen 1, sub_group 0; byte 1 = 0x80 (128) -> 128 * 100 / 255 %
    decoded = decoder.decode_frame(0x6F9, bytes((0x01, 0x80, 0, 0, 0, 0, 0, 0)), timestamp=1.01)
    assert decoded is not None
    assert decoded["watch:calculated_load"] == pytest.approx(128.0 * 100.0 / 255.0, abs=1e-4)

    cleared = provider.clear(_FakeConn())
    assert cleared.active is False
    assert sent[-1][0] == 0x6FF and sent[-1][1][0] == 0x10


def test_nissan_ncs_dynamic_watch_provider_expands_bytes_and_decodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watch, _protocols = _load_plugin_telemetry_modules(monkeypatch)
    provider = watch.NissanNcsDynamicWatchProvider(lid=0x81)
    catalog = provider.catalog_for()
    assert catalog is not None
    calc_load = catalog.get("calculated_load")
    etc_comp = catalog.get("etc_airflow_compensation_word_1218")
    assert calc_load is not None and etc_comp is not None

    plan = provider.plan([calc_load, etc_comp])
    assert plan.bytes_used == 3

    defined: list[tuple[tuple[int, ...], int]] = []

    class _FakeNcsSession:
        def nissan_define_dynamic_lid(self, addresses, *, lid=0x81):
            defined.append((tuple(addresses), lid))

    st = provider.apply(_FakeNcsSession(), plan)
    assert st.active is True and st.confirmed is True
    assert len(defined) == 1
    assert len(defined[0][0]) == 3 and defined[0][1] == 0x81

    # Packed order is width-descending: 2-byte etc_comp then 1-byte calc_load.
    out = provider.decode_lid_response(struct.pack(">HB", 0x0123, 0xFF))
    assert out["watch:etc_airflow_compensation_word_1218"] == pytest.approx(0x0123)
    assert out["watch:calculated_load"] == pytest.approx(100.0, abs=1e-4)


def test_plugin_zip_bundles_vq_telemetry_def_and_watch(tmp_path: Path) -> None:
    summary = build_plugin_zip.build_plugin_archive(output_dir=tmp_path, repo_root=ROOT)
    zip_pack = data_pack.load_data_pack_from_zip(summary.zip_path)
    assert zip_pack.has_telemetry_def is True
    raw_def = zip_pack.load_telemetry_def()
    assert raw_def is not None
    tdef = load_telemetry_def(raw_def)
    assert compute_wire_crc16(tdef) == 0x94E7


def test_demo_generator_stock_and_ecu_parity_with_telemetry_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _watch, protocols = _load_plugin_telemetry_modules(monkeypatch)
    gen = telemetry_model.DemoGenerator()
    dash = telemetry_model.DashboardModel()
    dec = protocols.VqCanFrameDecoder()

    for tick in range(1, 20):
        t = 1.0 + tick * telemetry_model.BASE_TICK_SECONDS
        ws_frames = (
            telemetry_model.FrameRecord(0x284, struct.pack(">HHH", 12000, 12000, 6000), timestamp=t),
            telemetry_model.FrameRecord(0x285, struct.pack(">HH", 12240, 12240), timestamp=t),
        )
        for frame in (*gen.stock_context(tick, t), *ws_frames, *gen.group(tick, t)):
            dash.process_frame(frame, now=t)
            dec.decode_frame(frame.arbitration_id, bytes(frame.data), timestamp=t)

    assert dash.schema_verified is True
    assert dec.schema_verified is True
    for key in (
        "rpm",
        "vehicle_speed_kmh",
        "coolant",
        "target_afr",
        "injection_average_ms",
        "total_fuel_trim_b1_pct",
        "total_fuel_trim_b2_pct",
        "lambda_error_b1_pct",
        "lambda_error_b2_pct",
        "idc_b1_pct",
        "idc_b2_pct",
        "rear_wheel_slip_pct",
    ):
        assert dec._latest_values[key] == pytest.approx(dash.value(key), abs=1e-3), key
