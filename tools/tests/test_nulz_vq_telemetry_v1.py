"""Tests for declarative vq-telemetry-def.json, VqCanFrameDecoder, and Dynamic Watch."""

from __future__ import annotations

import importlib
import json
import struct
import sys
from pathlib import Path
from typing import Any

import pytest
from nulz_telemetry import compute_wire_crc16, load_telemetry_def

from tools.logs import build_telemetry_def
from tools.nulz_vq_plugin import build_plugin_zip, data_pack
from tools.tests.test_nulz_vq_dtc import _install_nulz_diag_stubs

ROOT = Path(__file__).resolve().parents[2]
WIRE_SCHEMA_PATH = ROOT / "defs" / "telemetry" / "can-telemetry-schema.json"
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
    # Canonical semantic priorities win deterministically over secondary mirrors.
    assert by_key["rpm"].semantic_priority < by_key["stock_rpm"].semantic_priority
    assert by_key["coolant"].semantic_priority < by_key["coolant_551_c"].semantic_priority
    assert by_key["normalized_load"].semantic_priority < by_key["bfs"].semantic_priority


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

    # Frame 6 & 7: wire nominal 0x6400 (100% -> 0.0% centered) for STFT & LTFT
    # -> total_fuel_trim == 0.0%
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

    # After clear(), stale watch:* values are purged from decoder._latest_values.
    decoder.decode_frame(0x180, struct.pack(">H", 16000) + bytes(6), timestamp=1.02)
    assert "watch:calculated_load" not in decoder._latest_values


def test_dynamic_watch_providers_fail_closed_on_invalid_addresses_and_tx_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nulz_telemetry import (
        ChannelDef,
        DynamicBinding,
        DynamicSignalDef,
        DynamicWatchPlan,
        LinearCodec,
    )

    watch, _protocols = _load_plugin_telemetry_modules(monkeypatch)
    vq_watch = watch.VqDynamicWatchProvider()

    def _sig(name: str, addr: int, width: int) -> DynamicSignalDef:
        return DynamicSignalDef(
            channel=ChannelDef(key=name, label=name, unit="", group="Watch"),
            codec=LinearCodec(1.0, 0.0),
            binding=DynamicBinding(kind="ram", address=addr, width=width),
        )

    # Misaligned 2-byte RAM address must be rejected before encoding CAN frames.
    bad_align = DynamicWatchPlan(
        groups=((_sig("unaligned", 0xFFFF0001, 2),),), divider=1, generation=1
    )
    with pytest.raises(ValueError, match="aligned"):
        vq_watch.encode_apply_frames(bad_align)

    # Address outside 0xFFFF0000..0xFFFFBFFF must be rejected.
    bad_range = DynamicWatchPlan(
        groups=((_sig("flash_addr", 0x00001000, 1),),), divider=1, generation=1
    )
    with pytest.raises(ValueError, match="outside RAM window"):
        vq_watch.encode_apply_frames(bad_range)

    # Rejected send_frame (False) must record last_error and keep provider inactive.
    good_plan = DynamicWatchPlan(groups=((_sig("ok", 0xFFFF0000, 2),),), divider=1, generation=1)

    class _RejectConn:
        def send_frame(self, _cid: int, _data: bytes) -> bool:
            return False

    with pytest.raises(RuntimeError, match="rejected"):
        vq_watch.apply(_RejectConn(), good_plan)
    assert vq_watch.status().active is False
    assert "rejected" in vq_watch.status().last_error

    # Nissan 0xAC provider rejects addresses outside 0xFFFF0000..0xFFFFFFFF and >62 bytes.
    ncs_watch = watch.NissanNcsDynamicWatchProvider()
    with pytest.raises(ValueError, match="outside"):
        ncs_watch.expand_byte_addresses(bad_range)
    too_many = DynamicWatchPlan(
        groups=(tuple(_sig(f"s{i}", 0xFFFF0000 + i * 4, 4) for i in range(16)),),
        divider=1,
        generation=1,
    )
    with pytest.raises(ValueError, match="1..62"):
        ncs_watch.expand_byte_addresses(too_many)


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


def test_demo_generator_stock_and_ecu_frames_decode_derived_channels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import dataclass

    _watch, protocols = _load_plugin_telemetry_modules(monkeypatch)

    @dataclass(frozen=True)
    class _FrameRecord:
        arbitration_id: int
        data: bytes
        timestamp: float | None = None
        is_extended_id: bool = False
        dlc: int | None = None

    monkeypatch.setattr(sys.modules["nulz.sdk"], "FrameRecord", _FrameRecord, raising=False)
    demo = importlib.import_module("tools.nulz_vq_plugin.demo")
    provider = demo.VqDemoSourceProvider()
    dec = protocols.VqCanFrameDecoder()

    for tick in range(20):
        t = 1.0 + tick * demo.VQ_DEMO_INTERVAL_SECONDS
        for frame in provider.step(t, demo.VQ_DEMO_INTERVAL_SECONDS):
            dec.decode_frame(frame.arbitration_id, bytes(frame.data), timestamp=t)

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
        assert key in dec._latest_values, key
        assert dec._latest_values[key] is not None, key
    assert dec._latest_values["total_fuel_trim_b1_pct"] == pytest.approx(
        dec._latest_values["stft_b1"] + dec._latest_values["ltft_b1"], abs=1e-3
    )
    assert dec._latest_values["total_fuel_trim_b2_pct"] == pytest.approx(
        dec._latest_values["stft_b2"] + dec._latest_values["ltft_b2"], abs=1e-3
    )
    assert dec._latest_values["idc_b1_pct"] == pytest.approx(
        dec._latest_values["injection_0"] * dec._latest_values["rpm"] / 1200.0, abs=1e-3
    )
    assert dec._latest_values["idc_b2_pct"] == pytest.approx(
        dec._latest_values["injection_1"] * dec._latest_values["rpm"] / 1200.0, abs=1e-3
    )


def _install_presets_and_events_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    import types
    from dataclasses import dataclass, field

    sdk_mod = sys.modules["nulz.sdk"]

    @dataclass(frozen=True)
    class AxisBindingRule:
        rule_id: str
        channel_key: str
        units_all: tuple[str, ...] = ()
        units_any: tuple[str, ...] = ()
        scale_expr: str = "1.0"
        priority: int = 100

    class PresetProvider:
        pass

    @dataclass(frozen=True)
    class SessionPreset:
        id: str
        name: str
        workspace: object
        description: str = ""
        builtin: bool = False

    @dataclass(frozen=True)
    class VehicleDynoProfile:
        name: str
        mass_kg: float
        cd: float
        frontal_area_m2: float
        crr: float
        gear_ratio: float
        final_drive: float
        tire_diameter_mm: float
        max_rpm: float = 7500.0

    @dataclass(frozen=True)
    class VirtualParam:
        id: str
        name: str
        alias: str
        formula: str
        unit: str = ""
        digits: int = 2
        description: str = ""

    @dataclass(frozen=True)
    class EventRecord:
        time: float
        kind: str
        label: str
        source: str = "auto"

    class EventRule:
        pass

    class EventRuleProvider:
        pass

    @dataclass(frozen=True)
    class WidgetSpec:
        id: str
        type: str
        title: str
        ids: tuple[str, ...]
        x: int
        y: int
        w: int
        h: int
        options: dict[str, Any] = field(default_factory=dict)

    @dataclass(frozen=True)
    class TabSpec:
        id: str
        name: str
        widgets: tuple[WidgetSpec, ...]

    @dataclass(frozen=True)
    class Workspace:
        version: int
        active_tab_id: str
        tabs: tuple[TabSpec, ...]
        color_mode: str = "significant"
        colors: dict[str, Any] = field(default_factory=dict)
        virtuals: tuple[VirtualParam, ...] = ()

    @dataclass(frozen=True)
    class ProtocolParameter:
        key: str
        param_id: str = ""
        label: str = ""
        group: str = ""
        unit: str = ""
        digits: int = 2
        numeric: bool = True
        description: str = ""
        logparam: str | None = None

    for name, obj in (
        ("ProtocolParameter", ProtocolParameter),
        ("AxisBindingRule", AxisBindingRule),
        ("PresetProvider", PresetProvider),
        ("SessionPreset", SessionPreset),
        ("VehicleDynoProfile", VehicleDynoProfile),
        ("VirtualParam", VirtualParam),
        (
            "tire_diameter_mm_from_size",
            lambda w, a, r: float(w) * float(a) / 50.0 + float(r) * 25.4,
        ),
        ("EventRecord", EventRecord),
        ("EventRule", EventRule),
        ("EventRuleProvider", EventRuleProvider),
    ):
        setattr(sdk_mod, name, obj)

    ws_mod = types.ModuleType("nulz.workspace")
    for attr_name, attr_val in (
        ("WORKSPACE_VERSION", 1),
        ("TabSpec", TabSpec),
        ("WidgetSpec", WidgetSpec),
        ("Workspace", Workspace),
    ):
        setattr(ws_mod, attr_name, attr_val)
    monkeypatch.setitem(sys.modules, "nulz.workspace", ws_mod)


def test_presets_and_event_rules_match_decoder_catalog_and_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_nulz_diag_stubs(monkeypatch)
    _install_presets_and_events_stubs(monkeypatch)
    for mod_name in (
        "tools.nulz_vq_plugin.watch",
        "tools.nulz_vq_plugin.protocols",
        "tools.nulz_vq_plugin.presets",
        "tools.nulz_vq_plugin.events",
    ):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    protocols = importlib.import_module("tools.nulz_vq_plugin.protocols")
    presets = importlib.import_module("tools.nulz_vq_plugin.presets")
    events = importlib.import_module("tools.nulz_vq_plugin.events")

    proto = protocols.VqTelemetryV3Protocol()
    dec = protocols.VqCanFrameDecoder()
    proto_keys = {p.key for p in proto.supported_parameters()}
    dec_keys = {p.key for p in dec.supported_parameters()}
    assert proto_keys == dec_keys
    assert dec.channel_defs() == dec.supported_parameters()

    # 1. Every channel referenced in VQ HR Standard preset tabs and alerts must exist.
    preset_provider = presets.VqPresetProvider()
    virtual_keys = {f"fx:{vp.alias}" for vp in preset_provider.default_virtuals()}
    aliases = set(preset_provider.channel_aliases().values())
    ws = presets.vq_standard_workspace()
    knock_alert_values: list[str] = []
    for tab in ws.tabs:
        for widget in tab.widgets:
            for ch_key in widget.ids:
                if ch_key.startswith("fx:"):
                    assert ch_key in virtual_keys, f"unknown virtual {ch_key} in {widget.id}"
                else:
                    assert ch_key in proto_keys, f"missing channel {ch_key} in {widget.id}"
            for alert in widget.options.get("alerts") or ():
                ach = alert.get("channel")
                if ach and ach != "*" and not ach.startswith("fx:"):
                    assert ach in proto_keys, f"missing alert channel {ach} in {widget.id}"
                if ach == "knock_surface_state":
                    knock_alert_values.append(str(alert.get("value")))
    assert "HIGH_DETONATION" in knock_alert_values
    # Every default virtual formula references known aliases from telemetry def.
    for vp in preset_provider.default_virtuals():
        for tok in ("mafb1", "mafb2", "stft1", "stft2", "afr1", "afr2", "cvtc_in1", "cvtc_in2"):
            if tok in vp.formula:
                assert tok in aliases, f"missing alias {tok} for virtual {vp.alias}"

    # 2. Event rules fire cleanly on decoded CAN frames (MAP switch & Launch Control).
    class _ModelView:
        def __init__(self, values: dict[str, object]) -> None:
            self._values = values

        def value(self, key: str):
            return self._values.get(key)

    map_rule = events._VqSelectedMapEventRule()
    lc_rule = events._VqLaunchControlEventRule()
    knock_rule = events._VqKnockEventRule()

    # Frame 3: active_map_index = 0 -> selected_map = 1,
    # then active_map_index = 2 -> selected_map = 3.
    dec.decode_frame(0x6F3, struct.pack(">HHHBB", 7350, 7350, 16384, 10, 0), timestamp=1.0)
    assert map_rule.observe(1.0, _ModelView(dec._latest_values)) == ()
    dec.decode_frame(0x6F3, struct.pack(">HHHBB", 7350, 7350, 16384, 10, 2), timestamp=1.5)
    map_events = map_rule.observe(1.5, _ModelView(dec._latest_values))
    assert len(map_events) == 1
    assert map_events[0].label == "MAP 1 to MAP 3"

    # Frame 2: rolling_launch_phase 0 (IDLE) -> 1 (ACTIVE), knock_surface_state = HIGH_DETONATION.
    dec.decode_frame(0x6F2, struct.pack(">HHHBB", 500, 500, 100, 0x00, 0), timestamp=2.0)
    assert lc_rule.observe(2.0, _ModelView(dec._latest_values)) == ()
    dec.decode_frame(0x6F2, struct.pack(">HHHBB", 500, 500, 100, 0x40, 1), timestamp=2.5)
    assert dec._latest_values["knock_surface_state"] == "HIGH_DETONATION"
    lc_events = lc_rule.observe(2.5, _ModelView(dec._latest_values))
    assert len(lc_events) == 1
    assert lc_events[0].label == "Launch Control active"

    # Frame 0/1: knock_count_latched 0 -> 2 fires Knock retard begins.
    dec.decode_frame(0x6F1, struct.pack(">HHBBBB", 500, 1000, 128, 0, 0, 0), timestamp=3.0)
    assert knock_rule.observe(3.0, _ModelView(dec._latest_values)) == ()
    dec.decode_frame(0x6F1, struct.pack(">HHBBBB", 500, 1000, 128, 0, 2, 0), timestamp=3.5)
    k_events = knock_rule.observe(3.5, _ModelView(dec._latest_values))
    assert len(k_events) == 1
    assert k_events[0].label == "Knock retard begins"


def test_watch_spacing_clear_validation_presets_ecu_matching_and_ram_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify MB31 spacing, fail-closed clear, preset loading, cal_id match, and MMIO block."""
    import ast
    import tomllib
    from types import SimpleNamespace

    from nulz_telemetry import ChannelDef, DynamicBinding, DynamicSignalDef, LinearCodec

    from tools.logs.telemetry_def import decode_stock_frame

    _install_nulz_diag_stubs(monkeypatch)
    watch = importlib.import_module("tools.nulz_vq_plugin.watch")
    protocols = importlib.import_module("tools.nulz_vq_plugin.protocols")

    # 1. Watch catalog preserves all 9 presets and matches real ECU cal_id formats.
    sleeps: list[float] = []
    wp = watch.VqDynamicWatchProvider(inter_frame_delay_s=0.025, sleep=sleeps.append)
    cat = wp.catalog_for({"cal_id": "23710-JK08A"})
    assert cat is not None
    assert len(cat.presets) >= 9
    assert wp.catalog_for({"cal_id": "1JK08A"}) is not None
    assert wp.catalog_for({"layout": "1me3b", "cal_id": "23710-JK08A"}) is None

    # 2. apply() spaces frames by inter_frame_delay_s for MB31 polling.
    sigs = [cat.signals[0], cat.signals[1]]
    plan = wp.plan(sigs, divider=2)

    class _RecordingConn:
        def __init__(self, *, fail_at: int | None = None, listen_only: bool = False) -> None:
            self.config = SimpleNamespace(listen_only=listen_only)
            self.frames: list[tuple[int, bytes]] = []
            self.fail_at = fail_at
            self._calls = 0

        def send_frame(self, arb_id: int, data: bytes) -> bool:
            call_idx = self._calls
            self._calls += 1
            if self.fail_at is not None and call_idx == self.fail_at:
                return False
            self.frames.append((arb_id, bytes(data)))
            return True

    conn = _RecordingConn()
    wp.apply(conn, plan)
    assert len(conn.frames) == 3  # 2 WATCH_SLOT + 1 WATCH_COMMIT
    assert len(sleeps) == 2 and all(s == pytest.approx(0.025) for s in sleeps)

    # 3. Partial apply failure sends best-effort WATCH_CLEAR and keeps previous active plan.
    sleeps.clear()
    partial_conn = _RecordingConn(fail_at=1)
    plan2 = wp.plan(sigs, divider=1)
    with pytest.raises(RuntimeError, match="rejected"):
        wp.apply(partial_conn, plan2)
    assert wp.status().generation == plan.generation
    assert partial_conn.frames[-1][1][0] == 0x10  # best-effort WATCH_CLEAR

    # 4. clear() fails closed on listen_only and send_frame() == False.
    with pytest.raises(RuntimeError, match="listen-only"):
        wp.clear(_RecordingConn(listen_only=True))
    assert wp.status().active is True
    with pytest.raises(RuntimeError, match="rejected"):
        wp.clear(_RecordingConn(fail_at=0))
    assert wp.status().active is True

    # 5. Non-zero tail padding in 0x6F9 is rejected.
    one_sig = cat.signals[0]
    one_plan = wp.plan([one_sig], divider=1)
    wp.apply(_RecordingConn(), one_plan)
    bad_tail = bytearray(8)
    bad_tail[0] = one_plan.generation
    bad_tail[7] = 0xAA  # non-zero tail byte
    assert wp.decode_watch_frame(bytes(bad_tail)) == {}
    assert wp.status().unknown_frames == 1

    # 6. Nissan NCS 0xAC rejects MMIO 0xFFFFC000 and allows SH7059 on-chip RAM 0xFFFE8000.
    mmio_sig = DynamicSignalDef(
        channel=ChannelDef(key="mmio_reg", label="MMIO", unit="", group="Test"),
        codec=LinearCodec(1.0, 0.0),
        binding=DynamicBinding(kind="ram", address=0xFFFFC000, width=1),
    )
    mmio_plan = watch.DynamicWatchPlan(groups=((mmio_sig,),), divider=1, generation=1)
    with pytest.raises(ValueError, match="RAM window"):
        watch.NissanNcsDynamicWatchProvider.expand_byte_addresses(mmio_plan)

    sh7059_sig = DynamicSignalDef(
        channel=ChannelDef(key="sh7059_var", label="SH7059", unit="", group="Test"),
        codec=LinearCodec(1.0, 0.0),
        binding=DynamicBinding(kind="ram", address=0xFFFE8000, width=2),
    )
    sh7059_plan = watch.DynamicWatchPlan(groups=((sh7059_sig,),), divider=1, generation=1)
    assert watch.NissanNcsDynamicWatchProvider.expand_byte_addresses(sh7059_plan) == (
        0xFFFE8000,
        0xFFFE8001,
    )

    # 7. Idle knock_margin_min_ch* == 0x7FFF (32767) is ignored;
    #    knock_surface_state 0 == HIGH_OCTANE.
    dec = protocols.VqCanFrameDecoder()
    assert dec.decode_frame(0x6F4, struct.pack(">hhhh", 0x7FFF, 0x7FFF, 12, 0x7FFF)) == {
        "knock_margin_min_ch4": 12.0
    }
    f2_idle = dec.decode_frame(0x6F2, struct.pack(">HHHBB", 500, 500, 100, 0x00, 0))
    assert f2_idle is not None and f2_idle["knock_surface_state"] == "HIGH_OCTANE"

    # 8. Stock CAN 0x176 with turbine == 0 explicitly clears tcm_speed_ratio (None).
    s176 = decode_stock_frame(0x176, struct.pack(">HH", 2000, 0))
    assert "tcm_speed_ratio" in s176 and s176["tcm_speed_ratio"] is None

    # 9. Schema mismatch on 0x6F8 blocks ecu_stream 0x6F0..0x6F7 while keeping stock CAN.
    dec2 = protocols.VqCanFrameDecoder()
    dec2.decode_frame(0x6F8, struct.pack(">BHBBBBB", 3, 0xDEAD, 0, 0, 0, 0, 0))
    assert dec2.reported_identity == (3, 0xDEAD)
    assert dec2.schema_verified is False
    assert dec2.decode_frame(0x6F0, struct.pack(">HHHH", 1000, 1000, 500, 64)) is None
    assert dec2.decode_frame(0x180, struct.pack(">H", 8000) + bytes(6)) is not None

    # 10. Invalid base_can_id raises without mutating previous base_can_id.
    with pytest.raises(ValueError, match="0x001..0x6F0"):
        dec2.base_can_id = 0x7F8
    assert dec2.base_can_id == 0x6F0

    # 11. plugin.toml capabilities and version stay in sync with plugin.py.
    toml_doc = tomllib.loads((ROOT / "tools" / "nulz_vq_plugin" / "plugin.toml").read_text())
    plugin_ast = ast.parse((ROOT / "tools" / "nulz_vq_plugin" / "plugin.py").read_text())
    py_caps: set[str] | None = None
    py_ver: str | None = None
    for node in plugin_ast.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "VQ_PLUGIN_CAPABILITIES"
            and node.value is not None
        ):
            py_caps = set(ast.literal_eval(node.value))
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "VQ_PLUGIN_VERSION":
                    py_ver = str(ast.literal_eval(node.value))
    assert py_caps is not None
    assert set(toml_doc["plugin"]["capabilities"]) == py_caps
    assert py_ver is not None and toml_doc["plugin"]["version"] == py_ver
