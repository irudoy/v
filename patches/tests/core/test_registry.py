"""Contract tests for the declarative firmware feature registry and public facades."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

from patches import (
    can_telemetry,
    launch_control,
    live_tuning,
    map_switching,
    registry,
    rom_address_profiles,
    rotational_idle,
    runtime_targets,
)
from patches.core import layout as core_layout

ROOT = Path(__file__).resolve().parents[3]


def test_registry_declares_five_features_in_build_order_with_existing_assets() -> None:
    assert tuple(desc.key for desc in registry.FEATURES) == (
        "map_switching",
        "launch_control",
        "can_telemetry",
        "rotational_idle",
        "live_tuning",
    )
    assert tuple(desc.slug for desc in registry.FEATURES) == (
        "map-switching",
        "launch-control",
        "can-telemetry",
        "rotational-idle",
        "live-tuning",
    )
    assert registry.RUNTIME_STATE_OWNERS == (
        "map_switching",
        "launch_control",
    )
    for desc in registry.FEATURES:
        assert desc.manifest_path(root=ROOT).is_file()
        assert desc.payloads_path(root=ROOT).is_file()
        for spec_rel in desc.specs:
            assert (ROOT / spec_rel).is_file()
        for manifest_path in desc.iter_manifest_paths(root=ROOT):
            assert manifest_path.is_file()
            assert registry.feature_for_manifest(manifest_path, root=ROOT) is desc


def test_registry_supports_rom_replaces_hardcoded_1me3b_branch() -> None:
    profiles = rom_address_profiles.load_registry()
    lt = registry.feature("live_tuning")
    assert lt.supports_rom("JK08A", exact_roms=runtime_targets.EXACT_ROMS)
    assert lt.supports_rom("1ME3B", profile=profiles["1ME3B"])
    assert not lt.supports_rom("1EK7A", profile=profiles["1EK7A"])
    assert lt.manifest_path("1ME3B", root=ROOT).name == "live-tuning-1me3b-layout.toml"
    assert lt.payloads_path("1ME3B", root=ROOT).name == "live-tuning-1me3b-payloads.toml"

    ms = registry.feature("map_switching")
    assert ms.supports_rom("1ND0A", profile=profiles["1ND0A"])

    can = registry.feature("can_telemetry")
    assert can.supports_rom("JK08A", exact_roms=runtime_targets.EXACT_ROMS)
    assert not can.supports_rom("1ND0A", profile=profiles["1ND0A"])
    assert not can.supports_rom("1EK7A", profile=profiles["1EK7A"])


def test_resolve_assembly_source_uses_feature_manifest_directory() -> None:
    assert (
        registry.resolve_assembly_source(
            "map-switching-selector-host.s", feature_key="map_switching"
        )
        == ROOT / "patches" / "map_switching" / "map-switching-selector-host.s"
    )
    assert (
        registry.resolve_assembly_source("can-telemetry-capture.s", feature_key="can_telemetry")
        == ROOT / "patches" / "can_telemetry" / "can-telemetry-capture.s"
    )
    assert (
        registry.resolve_assembly_source(
            "live-tuning-1me3b-hooks.s", feature_key="live_tuning", rom="1ME3B"
        )
        == ROOT / "patches" / "live_tuning" / "live-tuning-1me3b-hooks.s"
    )
    assert (
        registry.resolve_assembly_source("rotational-idle-engine.s")
        == ROOT / "patches" / "rotational_idle" / "rotational-idle-engine.s"
    )


def test_every_feature_exports_read_only_romviz_dto() -> None:
    for desc in registry.FEATURES:
        layout = desc.load_layout()
        export = desc.export_romviz(layout)
        assert export.feature_key == desc.key
        assert export.code_regions
        assert export.hooks
        assert export.ram_blocks
        assert export.claimed_ranges

    jk08a_specs = registry.romviz_specs_for_rom("JK08A")
    assert tuple(spec.patch_id for spec in jk08a_specs) == (
        "map-switching",
        "launch-control",
        "can-telemetry",
        "rotational-idle",
        "live-tuning",
    )
    me3b_specs = registry.romviz_specs_for_rom("1ME3B")
    assert tuple(spec.patch_id for spec in me3b_specs) == ("live-tuning",)


@pytest.mark.parametrize(
    "facade",
    (map_switching, launch_control, can_telemetry, rotational_idle, live_tuning),
)
def test_feature_facades_resolve_every_declared_public_export(facade: ModuleType) -> None:
    exported = facade.__all__
    assert exported
    for name in exported:
        assert getattr(facade, name) is not None
    with pytest.raises(AttributeError):
        facade.__getattr__("_nonexistent_symbol_name")


def test_no_retired_apply_cli_or_feature_prefix_heuristic_remains() -> None:
    retired = sorted((ROOT / "patches").glob("*/apply_*.py"))
    assert retired == []
    render_src = (ROOT / "patches" / "_runtime_targets_render.py").read_text(encoding="utf-8")
    assert "_FEATURE_PREFIX_DIRS" not in render_src
    rt_src = (ROOT / "patches" / "runtime_targets.py").read_text(encoding="utf-8")
    assert 'rom == "1ME3B"' not in rt_src


def test_validate_assembled_blob_honors_allow_placeholder_when_payloads_ready() -> None:
    unit = core_layout.AssemblyUnit(
        key="probe",
        source="probe.s",
        span=core_layout.AddressRange(0xD0000, 0xD0004, "probe"),
        fill=0xFF,
        language="sh2e",
        expected_sha256=core_layout.PLACEHOLDER_SHA256,
        instruction_count=1,
        data_bytes=2,
        code_regions=("probe",),
    )
    raw = b"\x00\x09\xff\xff"
    assert (
        core_layout.validate_assembled_blob(unit, raw, payloads_ready=True, allow_placeholder=True)
        == raw
    )
    with pytest.raises(ValueError, match="expected_sha256 is unset"):
        core_layout.validate_assembled_blob(unit, raw, payloads_ready=True, allow_placeholder=False)


def test_load_toml_payloads_raises_value_error_on_malformed_units_schema(tmp_path: Path) -> None:
    layout = map_switching.load_layout()
    bad_units = tmp_path / "bad-units.toml"
    bad_units.write_text('schema_version = 1\nunits = "not-a-table"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"missing \[units\] table"):
        core_layout.load_toml_payloads(layout, bad_units)

    bad_entry = tmp_path / "bad-entry.toml"
    lines = ["schema_version = 1", "[units]"]
    for idx, unit in enumerate(layout.assembly_units):
        lines.append(f"{unit.key} = 123" if idx == 0 else f'{unit.key} = ""')
    bad_entry.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="payload is not text"):
        core_layout.load_toml_payloads(layout, bad_entry)
