"""Static source parser, SH-2E mnemonic auditor, and payload manifest helpers
for JK08A Launch Control (LCCF v1).
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches.launch_control import launch_control_layout as layout_model  # noqa: E402
from patches.map_switching import map_switching_assembly as common  # noqa: E402
from patches.map_switching import map_switching_layout as base_layout_model  # noqa: E402

DEFAULT_PAYLOADS = Path(__file__).with_name("launch-control-payloads.toml")
ALLOWED_MNEMONICS = common.SH7058S_SH2E_MNEMONICS | {"bsr"}

SOURCE_LABELS = {
    "periodic_wrapper": "lc_periodic_wrapper",
    "selector_arbiter": "lc_selector_arbiter",
    "startup_wrapper": "lc_startup_wrapper",
    "ignition_adapter": "lc_ignition_adapter",
    "speed_controller": "lc_speed_controller",
    "feedback_arbiter": "lc_feedback_arbiter",
    "spark_cut": "lc_spark_cut",
    "spark_events": "lc_spark_events",
    "rpm_controller": "lc_rpm_controller",
    "rpm_fraction": "lc_rpm_fraction",
    "control_publisher": "lc_control_publisher",
    "ignition_publisher": "lc_ignition_publisher",
    "actuation": "lc_actuation",
    "live_adjust": "lc_step_live_adjust",
    "validator": "lc_validate_config",
    "engine": "lc_engine",
    "state_check": "lc_state_check",
    "tach_180_wrapper": "lc_tach_180_wrapper",
    "tach_1f9_wrapper": "lc_tach_1f9_wrapper",
}

INTERNAL_ENTRIES = (
    ("wrappers", "lc_engine_entry", "engine", "lc_engine"),
    ("engine", "lc_eng_state_check", "state_check", "lc_state_check_masked"),
    ("engine", "lc_eng_validator", "validator", "lc_validate_config"),
    ("engine", "lc_eng_live_adjust", "live_adjust", "lc_step_live_adjust"),
    ("engine", "lc_eng_spd_ctrl", "speed_controller", "lc_speed_controller"),
    ("engine", "lc_eng_rpm_ctrl", "rpm", "lc_rpm_controller"),
    ("engine", "lc_eng_load_views", "state_check", "lc_load_views"),
    ("ignition_adapter", "lc_ign_publisher", "actuation", "lc_ignition_publisher"),
    ("speed_controller", "lc_spd_control_publisher", "actuation", "lc_control_publisher"),
    ("rpm", "lc_rpm_control_publisher", "actuation", "lc_control_publisher"),
    ("actuation", "lc_act_state_check", "state_check", "lc_state_check"),
    ("actuation", "lc_act_views", "state_check", "lc_views"),
    ("state_check", "lc_sc_q_entry", "actuation", "lc_q"),
    ("state_check", "lc_sc_byte_limits", "state_check", "lc_sc_byte_limit_table"),
)

EXTERNAL_MAP_SWITCHING_ENTRIES = (
    ("engine", "lc_eng_limiter_commit", "limiter_commit"),
    ("wrappers", "lc_map_selector_host", "selector_host"),
    ("wrappers", "lc_startup_base_chain", "startup_wrapper"),
    ("feedback_arbiter", "lc_feedback_base_wrapper", "cruise_feedback_wrapper"),
    ("tach_wrappers", "lc_tach_chain_180", "tach_180_wrapper"),
    ("tach_wrappers", "lc_tach_chain_1f9", "tach_1f9_wrapper"),
)


def load_payloads(
    layout: layout_model.Layout | None = None, path: Path | str = DEFAULT_PAYLOADS
) -> dict[str, bytes]:
    layout = layout or layout_model.load_layout()
    path = Path(path)
    with path.open("rb") as source:
        document = tomllib.load(source)
    if set(document) != {"schema_version", "units"} or document["schema_version"] != 1:
        raise ValueError(f"{path}: unsupported schema_version or keys")
    units_raw = document["units"]
    expected = set(layout.assembly_unit_by_key)
    if not isinstance(units_raw, dict) or set(units_raw) != expected:
        raise ValueError(f"{path}: payload unit set differs from layout")
    return {
        unit.key: layout_model.validate_assembled_blob(
            unit, bytes.fromhex("".join(units_raw[unit.key].split()))
        )
        for unit in layout.assembly_units
    }


def render_payloads(layout: layout_model.Layout, blobs: Mapping[str, bytes]) -> str:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError("payload unit set differs from layout")
    lines = [
        "# SHA-locked GNU SH-2E payloads for exact JK08A Launch Control (LCCF v1).",
        "# Each value covers the complete assembly-unit span, including 0xFF fill.",
        "",
        "schema_version = 1",
        "",
        "[units]",
    ]
    for unit in layout.assembly_units:
        blob = layout_model.validate_assembled_blob(unit, blobs[unit.key])
        encoded = blob.hex()
        lines.append(f'{unit.key} = """')
        lines.extend(encoded[i : i + 64] for i in range(0, len(encoded), 64))
        lines.append('"""')
    return "\n".join(lines) + "\n"


def _validate_unit_source(
    unit: base_layout_model.AssemblyUnit,
    layout: layout_model.Layout,
    patches_dir: Path,
) -> common.ParsedSource:
    path = patches_dir / unit.source
    pu = common.parse_source(path, unit.span.start, unit.span.end)
    for st in pu.statements:
        if st.kind == "instruction":
            mn = st.text.split()[0].lower()
            if mn not in ALLOWED_MNEMONICS:
                raise ValueError(
                    f"{path}:{st.line_number}: mnemonic {mn!r} outside audited SH-2E subset"
                )
    for rkey in unit.code_regions:
        label = SOURCE_LABELS[rkey]
        region = layout.code_region_by_key[rkey]
        actual = pu.labels.get(label)
        if actual != region.entry:
            raise ValueError(
                f"{unit.key}: label {label} at {actual}, expected {region.entry:#010x}"
            )
    ic = sum(1 for st in pu.statements if st.kind == "instruction")
    db = sum(st.size for st in pu.statements if st.kind != "instruction")
    if ic != unit.instruction_count or db != unit.data_bytes:
        raise ValueError(
            f"{unit.key}: counts ic={ic}/{unit.instruction_count} db={db}/{unit.data_bytes}"
        )
    return pu


def _validate_literal_links(parsed: dict[str, common.ParsedSource]) -> None:
    # Verify every cross-unit literal equals the exact target label address.
    for src_unit, lit_label, dst_unit, dst_label in INTERNAL_ENTRIES:
        src_pu = parsed[src_unit]
        dst_pu = parsed[dst_unit]
        lit_addr = src_pu.labels[lit_label]
        dst_addr = dst_pu.labels[dst_label]
        lit_stmt = next(s for s in src_pu.statements if s.address == lit_addr and s.kind == "long")
        actual = int(lit_stmt.text.split()[-1], 0)
        if actual != dst_addr:
            raise ValueError(
                f"{src_unit}:{lit_label} = {actual:#010x}, "
                f"expected {dst_unit}:{dst_label} = {dst_addr:#010x}"
            )

    # Verify every cross-layer literal against Map Switching layout entries.
    ms_regions = {
        region.key: region.entry for region in base_layout_model.load_layout().code_regions
    }
    for src_unit, lit_label, ms_region_key in EXTERNAL_MAP_SWITCHING_ENTRIES:
        src_pu = parsed[src_unit]
        lit_addr = src_pu.labels[lit_label]
        lit_stmt = next(s for s in src_pu.statements if s.address == lit_addr and s.kind == "long")
        actual = int(lit_stmt.text.split()[-1], 0)
        expected = ms_regions[ms_region_key]
        if actual != expected:
            raise ValueError(
                f"{src_unit}:{lit_label} = {actual:#010x}, "
                f"expected map_switching:{ms_region_key} = {expected:#010x}"
            )


def validate_assembly_sources(
    layout: layout_model.Layout | None = None,
) -> dict[str, common.ParsedSource]:
    layout = layout or layout_model.load_layout()
    patches_dir = Path(__file__).resolve().parent
    parsed = {
        unit.key: _validate_unit_source(unit, layout, patches_dir) for unit in layout.assembly_units
    }
    _validate_literal_links(parsed)
    return parsed
