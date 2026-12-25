"""Static source parser, SH-2E mnemonic auditor, and payload manifest helpers
for JK08A Rotational Idle.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import target_symbols  # noqa: E402
from patches.core import assembly as common  # noqa: E402
from patches.core import layout as core_layout  # noqa: E402
from patches.rotational_idle import rotational_idle_layout as layout_model  # noqa: E402

DEFAULT_PAYLOADS = Path(__file__).with_name("rotational-idle-payloads.toml")

SOURCE_LABELS = {
    "isc_wrapper": "ri_isc_wrapper",
    "isc_learn_wrapper": "ri_isc_learn_wrapper",
    "startup_wrapper": "ri_startup_wrapper",
    "periodic_wrapper": "ri_periodic_wrapper",
    "idle_air_wrapper": "ri_idle_air_wrapper",
    "stft_wrapper": "ri_stft_wrapper",
    "ltft_wrapper": "ri_ltft_wrapper",
    "iavl_wrapper": "ri_iavl_wrapper",
    "ignition_adapter": "ri_ignition_adapter",
    "feedback_arbiter": "ri_feedback_arbiter",
    "injector_hook": "ri_injector_hook",
    "engine": "ri_engine",
}


def load_payloads(
    layout: layout_model.Layout | None = None, path: Path | str = DEFAULT_PAYLOADS
) -> dict[str, bytes]:
    layout = layout or layout_model.load_layout()
    return core_layout.load_toml_payloads(
        layout,
        path,
        policy=core_layout.PayloadPolicy(schema_version=1, allow_placeholder=True),
    )


def render_payloads(layout: layout_model.Layout, blobs: Mapping[str, bytes]) -> str:
    return core_layout.render_toml_payloads(
        layout,
        blobs,
        header_lines=(
            "# SHA-locked GNU SH-2E payloads for exact JK08A Rotational Idle.",
            "# Each value covers the complete assembly-unit span, including 0xFF fill.",
            "",
        ),
        policy=core_layout.PayloadPolicy(schema_version=1, allow_placeholder=True),
    )


def _validate_unit_source(
    unit: core_layout.AssemblyUnit,
    layout: layout_model.Layout,
    patches_dir: Path,
) -> common.ParsedSource:
    path = core_layout.resolve_unit_source(patches_dir, unit)
    parsed_unit = common.parse_source(
        path,
        unit.span.start,
        unit.span.end,
        symbols=target_symbols.symbols_for_rom("JK08A"),
    )
    for statement in parsed_unit.statements:
        if statement.kind != "instruction":
            continue
        mnemonic = statement.text.split()[0].lower()
        if mnemonic not in common.SH7058S_SH2E_MNEMONICS:
            raise ValueError(
                f"{path}:{statement.line_number}: mnemonic {mnemonic!r} is "
                "outside the audited SH7058S SH-2E subset"
            )
    for region_key in unit.code_regions:
        label = SOURCE_LABELS[region_key]
        region = layout.code_region_by_key[region_key]
        actual = parsed_unit.labels.get(label)
        if actual != region.entry:
            raise ValueError(
                f"{unit.key}: label {label} at {actual}, expected {region.entry:#010x}"
            )
    if unit.instruction_count:
        actual_ic = sum(1 for item in parsed_unit.statements if item.kind == "instruction")
        if actual_ic != unit.instruction_count:
            raise ValueError(
                f"{unit.key}: instruction_count={actual_ic}, expected {unit.instruction_count}"
            )
    if unit.data_bytes:
        actual_db = sum(item.size for item in parsed_unit.statements if item.kind != "instruction")
        if actual_db != unit.data_bytes:
            raise ValueError(f"{unit.key}: data_bytes={actual_db}, expected {unit.data_bytes}")
    return parsed_unit


def validate_assembly_sources(
    layout: layout_model.Layout | None = None,
) -> dict[str, common.ParsedSource]:
    layout = layout or layout_model.load_layout()
    patches_dir = Path(__file__).resolve().parent
    return {
        unit.key: _validate_unit_source(unit, layout, patches_dir) for unit in layout.assembly_units
    }
