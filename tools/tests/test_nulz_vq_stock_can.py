"""Regression tests for stock Nissan CAN decoding in ``tools/nulz_vq_plugin``."""

from __future__ import annotations

import importlib
import struct
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools.tests.test_nulz_vq_dtc import _install_nulz_diag_stubs, _StubModule

ROOT = Path(__file__).resolve().parents[2]
STOCK_CAN_TOML = ROOT / "defs" / "telemetry" / "nissan-stock-can.toml"


def _load_stock_enum(frame_id: str, signal_key: str) -> dict[int, str]:
    doc = tomllib.loads(STOCK_CAN_TOML.read_text(encoding="utf-8"))
    frame = next(row for row in doc["stock_frames"] if row["id"] == frame_id)
    signal = next(row for row in frame["signals"] if row["key"] == signal_key)
    return {int(code): str(label) for code, label in signal["codec"]["values"].items()}


if TYPE_CHECKING:
    import pytest


def _load_plugin_modules(monkeypatch: pytest.MonkeyPatch):
    _install_nulz_diag_stubs(monkeypatch)
    sdk_mod: Any = sys.modules["nulz.sdk"]
    for attr in (
        "AxisBindingRule",
        "PresetProvider",
        "SessionPreset",
        "VehicleDynoProfile",
        "VirtualParam",
    ):
        if not hasattr(sdk_mod, attr):
            setattr(
                sdk_mod,
                attr,
                type(attr, (), {"__init__": lambda self, *_a, **_kw: None}),
            )
    if not hasattr(sdk_mod, "tire_diameter_mm_from_size"):
        sdk_mod.tire_diameter_mm_from_size = lambda *_a, **_kw: 675.0
    ws_mod = _StubModule("nulz.workspace")
    ws_mod.WORKSPACE_VERSION = 1
    for attr in ("TabSpec", "WidgetSpec", "Workspace"):
        setattr(ws_mod, attr, lambda *_a, **_kw: None)
    monkeypatch.setitem(sys.modules, "nulz.workspace", ws_mod)
    for mod_name in (
        "tools.nulz_vq_plugin.protocols",
        "tools.nulz_vq_plugin.presets",
    ):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    protocols = importlib.import_module("tools.nulz_vq_plugin.protocols")
    presets = importlib.import_module("tools.nulz_vq_plugin.presets")
    return protocols, presets


def test_0x180_rpm_uses_raw_div_8_scale_matching_telemetry_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protocols, presets = _load_plugin_modules(monkeypatch)

    # 700 RPM -> raw = 5600 (0x15E0), matching JK08A.can.md and JK78C (RPM = raw / 8 = raw * 0.125).
    payload = struct.pack(">H", 700 * 8) + bytes((0x33, 0x43, 0x2B, 0x40, 0x00, 0x00))
    decoded = protocols.decode_stock_nissan_frame(0x180, payload)
    assert decoded["rpm"] == 700.0
    assert decoded["stock_rpm"] == 700.0

    # Cross-check high RPM and invalid sentinel 0xFFFF.
    high = protocols.decode_stock_nissan_frame(0x180, struct.pack(">H", 7500 * 8) + bytes(6))
    assert high["rpm"] == 7500.0
    assert high["stock_rpm"] == 7500.0

    invalid = protocols.decode_stock_nissan_frame(0x180, b"\xff\xff\xff\xff\xff\x00\x00\x00")
    assert invalid["rpm"] is None
    assert invalid["stock_rpm"] is None
    assert invalid["can_actual_torque"] is None
    assert invalid["can_request"] is None

    # End-to-end via VqCanFrameDecoder (the studio plugin entry point).
    decoder = protocols.VqCanFrameDecoder()
    frame_out = decoder.decode_frame(0x180, payload)
    assert frame_out is not None
    assert frame_out["rpm"] == 700.0
    assert frame_out["stock_rpm"] == 700.0

    # Channel descriptions must not reference the legacy bogus 3.125 factor.
    for key in ("rpm", "stock_rpm"):
        assert "3.125" not in presets.VQ_CHANNEL_DESCRIPTIONS[key]
        assert "0.125" in presets.VQ_CHANNEL_DESCRIPTIONS[key]


def test_0x239_ascd_and_0x421_selector_match_stock_can_spec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    protocols, _presets = _load_plugin_modules(monkeypatch)
    ascd_codes = _load_stock_enum("stock_0x239_ascd_button", "ascd_button")
    prnd_codes = _load_stock_enum("stock_0x421_selector", "gear")

    # 0x239 byte 3 carries the one-hot steering-switch code (JK08A.can.md).
    for code, expected in ascd_codes.items():
        frame = bytes((0x00, 0x00, 0x00, code, 0x00))
        assert protocols.decode_stock_nissan_frame(0x239, frame) == {"ascd_button": expected}

    # Short <4 byte 0x239 frames must not misread byte 0.
    assert protocols.decode_stock_nissan_frame(0x239, bytes((0x08,))) == {}

    # 0x421 byte 0 matches nissan-stock-can.toml PRND enum including manual M1..M5.
    for code, expected in prnd_codes.items():
        assert protocols.decode_stock_nissan_frame(0x421, bytes((code, 0x00))) == {"gear": expected}
    assert protocols.decode_stock_nissan_frame(0x421, bytes((0x00,))) == {"gear": "TRANSITION"}
    assert protocols.decode_stock_nissan_frame(0x421, bytes((0xFF,))) == {"gear": "0xFF"}
