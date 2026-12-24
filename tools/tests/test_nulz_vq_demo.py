"""Deterministic unit tests for VqDemoSourceProvider and CAN Telemetry v3 round-trip."""

from __future__ import annotations

import struct
import sys
import tomllib
import types
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.nulz_vq_plugin import build_plugin_zip

if TYPE_CHECKING:
    import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = ROOT / "tools" / "nulz_vq_plugin"


@dataclass(frozen=True)
class _StubFrameRecord:
    arbitration_id: int
    data: bytes
    timestamp: float | None = None
    received_monotonic: float | None = None
    is_extended_id: bool = False
    is_remote_frame: bool = False
    is_error_frame: bool = False
    dlc: int | None = None


@dataclass(frozen=True)
class _StubDemoScenarioSpec:
    scenario_id: str
    label: str
    description: str = ""
    duration_seconds: float | None = None


@dataclass(frozen=True)
class _StubEventRecord:
    time: float
    kind: str
    label: str
    source: str = "auto"


class _StubModule(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)


def _install_nulz_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    if "nulz" in sys.modules:
        return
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
        "EventRule",
        "EventRuleProvider",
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
    sdk_mod.FrameRecord = _StubFrameRecord
    sdk_mod.DemoScenarioSpec = _StubDemoScenarioSpec
    sdk_mod.EventRecord = _StubEventRecord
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
    for mod_name in (
        "tools.nulz_vq_plugin.demo",
        "tools.nulz_vq_plugin.events",
        "tools.nulz_vq_plugin.protocols",
    ):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)


class _SimpleModel:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def value(self, key: str) -> Any:
        return self.values.get(key)


def test_vq_demo_initial_tick_verifies_schema_and_emits_all_ecu_and_stock_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_nulz_stubs(monkeypatch)
    from tools.nulz_vq_plugin.demo import VQ_DEMO_SOURCE_ID, VqDemoSourceProvider
    from tools.nulz_vq_plugin.protocols import VQ_STOCK_CAN_IDS, VqCanFrameDecoder

    provider = VqDemoSourceProvider()
    assert provider.source_id == VQ_DEMO_SOURCE_ID
    assert provider.mode == "frames"
    assert len(provider.scenarios()) == 1

    decoder = VqCanFrameDecoder()
    provider.reset()
    frames = provider.step(0.0, 0.0)
    emitted_ids = {f.arbitration_id for f in frames}
    expected_ecu_ids = {0x6F0 + off for off in range(9)}
    assert expected_ecu_ids.issubset(emitted_ids)
    assert set(VQ_STOCK_CAN_IDS).issubset(emitted_ids)
    assert frames[0].arbitration_id == 0x6F8

    decoded_all: dict[str, Any] = {}
    for frame in frames:
        assert not frame.is_extended_id
        assert len(frame.data) == 8
        out = decoder.decode_frame(frame.arbitration_id, frame.data, timestamp=0.0)
        assert out is not None, f"unhandled demo frame 0x{frame.arbitration_id:03X}"
        decoded_all.update(out)

    assert decoder.schema_verified is True
    assert decoder.reported_identity == (3, 0x94E7)
    assert decoded_all["protocol_version"] == 3
    assert decoded_all["schema_crc16"] == 0x94E7
    assert decoded_all["knock_margin_min_ch1"] is not None
    assert decoded_all["knock_margin_min_ch6"] is not None

    # Custom base_can_id remaps 0x6F0..0x6F8 cleanly.
    custom_provider = VqDemoSourceProvider(base_can_id_getter=lambda: 0x6A0)
    custom_decoder = VqCanFrameDecoder(base_can_id=0x6A0)
    custom_provider.reset()
    custom_frames = custom_provider.step(0.0, 0.0)
    assert custom_frames[0].arbitration_id == 0x6A8
    for frame in custom_frames:
        custom_decoder.decode_frame(frame.arbitration_id, frame.data, timestamp=0.0)
    assert custom_decoder.schema_verified is True


def test_vq_demo_full_cycle_populates_all_channels_events_and_hold_last_margins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_nulz_stubs(monkeypatch)
    from tools.nulz_vq_plugin.demo import VQ_DEMO_CYCLE_SECONDS, VqDemoSourceProvider
    from tools.nulz_vq_plugin.events import VqEventRuleProvider
    from tools.nulz_vq_plugin.protocols import VqCanFrameDecoder

    provider = VqDemoSourceProvider()
    decoder = VqCanFrameDecoder()
    rules = VqEventRuleProvider().create_rules()
    for rule in rules:
        rule.reset()

    provider.reset()
    model = _SimpleModel()
    seen_non_none: set[str] = set()
    events: list[tuple[str, str]] = []
    saw_idle_margin_sentinel = False
    saw_high_detonation = False
    saw_low_knock_margin = False
    saw_dfco_cut = False
    max_vss = 0.0
    min_lat_g = 0.0
    max_lat_g = 0.0

    # Step across one full 32s cycle at 50 Hz (1600 ticks).
    steps = int(VQ_DEMO_CYCLE_SECONDS / 0.02)
    for idx in range(steps):
        t = idx * 0.02
        frames = provider.step(t, 0.02 if idx > 0 else 0.0)
        for frame in frames:
            if frame.arbitration_id == 0x6F4 and idx > 0 and t < 3.8:
                raw_margins = struct.unpack(">hhhh", frame.data)
                if raw_margins == (0x7FFF, 0x7FFF, 0x7FFF, 0x7FFF):
                    saw_idle_margin_sentinel = True
                    # Hold-last keeps previously decoded knock margin intact.
                    assert decoder.latest_value("knock_margin_min_ch1") is not None
            out = decoder.decode_frame(frame.arbitration_id, frame.data, timestamp=t)
            if out is None:
                continue
            for key, val in out.items():
                model.values[key] = val
                if val is not None:
                    seen_non_none.add(key)
        for rule in rules:
            events.extend((ev.kind, ev.label) for ev in rule.observe(t, model))

        if model.value("knock_surface_state") == "HIGH_DETONATION":
            saw_high_detonation = True
        km1 = model.value("knock_margin_min_ch1")
        if isinstance(km1, (int, float)) and km1 < 0:
            saw_low_knock_margin = True
        if model.value("fuel_inhibit_mask") == (
            "CYLINDER_1 | CYLINDER_2 | CYLINDER_3 | CYLINDER_4 | CYLINDER_5 | CYLINDER_6"
        ):
            saw_dfco_cut = True
        vss = model.value("vehicle_speed_kmh")
        if isinstance(vss, (int, float)):
            max_vss = max(max_vss, float(vss))
        lat_g = model.value("lateral_g")
        if isinstance(lat_g, (int, float)):
            min_lat_g = min(min_lat_g, float(lat_g))
            max_lat_g = max(max_lat_g, float(lat_g))

    # Every declared channel in vq-telemetry-def.json receives a non-None value during one cycle.
    assert decoder.telemetry_def is not None
    expected_keys = {ch.key for ch in decoder.telemetry_def.all_channel_defs()}
    missing = sorted(expected_keys - seen_non_none)
    assert not missing, f"channels never populated in VQ demo cycle: {missing}"

    assert saw_idle_margin_sentinel is True
    assert saw_high_detonation is True
    assert saw_low_knock_margin is True
    assert saw_dfco_cut is True
    assert max_vss > 200.0
    assert min_lat_g < -0.4
    assert max_lat_g > 0.4

    # All three VqEventRuleProvider rule families trigger cleanly over one cycle.
    event_labels = {label for _kind, label in events}
    assert "MAP 1 to MAP 2" in event_labels
    assert "MAP 2 to MAP 1" in event_labels
    assert "Launch Control active" in event_labels
    assert "Launch Control cooldown" in event_labels
    assert "Launch Control idle" in event_labels
    assert "Knock retard begins" in event_labels
    assert "Knock retard ends" in event_labels


def test_vq_demo_kinematics_are_physically_continuous_and_bounded() -> None:
    from tools.nulz_vq_plugin.demo_model import VQ_DEMO_CYCLE_SECONDS, build_drive_state

    dt = 0.02
    steps = int(VQ_DEMO_CYCLE_SECONDS / dt)
    prev = build_drive_state(0.0, initial_tick=True)
    max_accel_g = 0.0
    max_decel_g = 0.0
    for idx in range(1, steps + 1):
        t = idx * dt
        cur = build_drive_state(t, initial_tick=False)
        dv_mps = (cur.kin.vss_kmh - prev.kin.vss_kmh) / 3.6
        accel_g = (dv_mps / dt) / 9.80665
        max_accel_g = max(max_accel_g, accel_g)
        max_decel_g = min(max_decel_g, accel_g)

        # Strong deceleration must come from active braking with closed throttle.
        if accel_g < -0.25:
            assert cur.kin.brake_switch == 1, f"decel {accel_g:.2f}g without brake at t={t:.2f}s"
            assert cur.kin.tps_pct < 10.0, f"decel {accel_g:.2f}g with high TPS at t={t:.2f}s"

        # Within the same gear while accelerating outside launch hold and shift transitions,
        # engine RPM must not drop abruptly.
        if (
            cur.kin.tcm_gear == prev.kin.tcm_gear
            and cur.kin.tcm_shift_flag == 0
            and prev.kin.tcm_shift_flag == 0
            and cur.kin.launch_phase == 0
            and prev.kin.launch_phase == 0
            and cur.kin.vss_kmh >= prev.kin.vss_kmh
            and not cur.kin.is_idle
            and not prev.kin.is_idle
        ):
            assert cur.kin.rpm >= prev.kin.rpm - 50.0, (
                f"unphysical RPM drop {prev.kin.rpm:.0f} -> {cur.kin.rpm:.0f} "
                f"in gear {cur.kin.tcm_gear} at t={t:.2f}s"
            )
        prev = cur

    assert max_accel_g <= 1.0, f"unphysical acceleration peak {max_accel_g:.2f}g"
    assert max_decel_g >= -1.0, f"unphysical deceleration peak {max_decel_g:.2f}g"


def test_vq_plugin_manifest_version_and_zip_include_demo_source(tmp_path: Path) -> None:
    toml_doc = tomllib.loads((PLUGIN_DIR / "plugin.toml").read_text(encoding="utf-8"))
    plugin_meta = toml_doc["plugin"]
    assert "demo_source" in plugin_meta["capabilities"]

    plugin_py = (PLUGIN_DIR / "plugin.py").read_text(encoding="utf-8")
    assert f'VQ_PLUGIN_VERSION = "{plugin_meta["version"]}"' in plugin_py
    assert '"demo_source"' in plugin_py

    summary = build_plugin_zip.build_plugin_archive(
        output_dir=tmp_path / "dist",
        repo_root=ROOT,
    )
    with zipfile.ZipFile(summary.zip_path, "r") as zf:
        members = set(zf.namelist())
        assert "demo.py" in members
        assert "demo_model.py" in members


def test_resolve_wire_identity_parses_schema_hex_and_rejects_booleans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_nulz_stubs(monkeypatch)
    from tools.nulz_vq_plugin import demo

    class _SchemaOnlyPack:
        def __init__(self, schema: dict[str, Any] | None) -> None:
            self._schema = schema

        def load_telemetry_def(self) -> dict[str, Any] | None:
            return None

        def load_telemetry_schema(self) -> dict[str, Any] | None:
            return self._schema

    def _resolve(schema: dict[str, Any] | None) -> tuple[int, int]:
        pack: Any = _SchemaOnlyPack(schema)
        return demo._resolve_wire_identity(pack)

    assert _resolve({"protocol_version": 4, "schema_crc16": "0x12AB"}) == (4, 0x12AB)
    assert _resolve({"protocol_version": "0x05", "schema_crc16": 0x34CD}) == (5, 0x34CD)
    default_id = (demo._DEFAULT_PROTOCOL_VERSION, demo._DEFAULT_SCHEMA_CRC16)
    for bad_schema in (
        {"protocol_version": True, "schema_crc16": "0x12AB"},
        {"protocol_version": 3, "schema_crc16": False},
        {"protocol_version": 3, "schema_crc16": "not-hex"},
        {"protocol_version": 3, "schema_crc16": "0x10000"},
    ):
        assert _resolve(bad_schema) == default_id
