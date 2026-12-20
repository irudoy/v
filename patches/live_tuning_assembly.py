#!/usr/bin/env python3
"""Static source parser, SH-2E mnemonic auditor, and payload manifest helpers
for exact JK08A Live Tuning (`LTCF` v1).
"""

from __future__ import annotations

from pathlib import Path
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import live_tuning_layout as layout_model
from patches import map_switching_assembly as common


DEFAULT_PAYLOADS = Path(__file__).with_name("live-tuning-payloads.toml")

SOURCE_LABELS = {
    "lt_fin_26770": "lt_fin_26770",
    "lt_fin_267cc": "lt_fin_267cc",
    "lt_fin_26848": "lt_fin_26848",
    "lt_fin_26b28": "lt_fin_26b28",
    "lt_fin_268a4": "lt_fin_268a4",
    "lt_fin_common": "lt_fin_common",
    "lt_axis_26944": "lt_axis_26944",
    "lt_axis_26984": "lt_axis_26984",
    "lt_axis_269c4": "lt_axis_269c4",
    "lt_axis_26a0c": "lt_axis_26a0c",
    "lt_axis_26b84": "lt_axis_26b84",
    "lt_axis_26bc4": "lt_axis_26bc4",
    "lt_axis_common": "lt_axis_common",
    "lt_1d_26944": "lt_1d_26944",
    "lt_1d_26984": "lt_1d_26984",
    "lt_1d_26b84": "lt_1d_26b84",
    "lt_1d_common": "lt_1d_common",
    "lt_r4_260bc": "lt_r4_260bc",
    "lt_r4_26410": "lt_r4_26410",
    "lt_r4_26388": "lt_r4_26388",
    "lt_r4_26370": "lt_r4_26370",
    "lt_r4_common": "lt_r4_common",
    "lt_startup_wrapper": "lt_startup_wrapper",
    "lt_main_wrapper": "lt_main_wrapper",
    "lt_sle1_isr": "lt_sle1_isr",
    "lt_mb26_submit": "lt_mb26_submit",
    "lt_control_dispatch": "lt_control_dispatch",
}


def load_payloads(layout=None, path=DEFAULT_PAYLOADS) -> dict[str, bytes]:
    layout = layout or layout_model.load_layout()
    path = Path(path)
    with path.open("rb") as source:
        document = tomllib.load(source)
    if set(document) != {"schema_version", "units"}:
        raise ValueError(f"{path}: expected only schema_version and units")
    if document["schema_version"] != 1:
        raise ValueError(f"{path}: unsupported schema_version")
    units_raw = document["units"]
    expected = set(layout.assembly_unit_by_key)
    if not isinstance(units_raw, dict) or set(units_raw) != expected:
        raise ValueError(f"{path}: payload unit set differs from layout")
    result: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        raw_text = units_raw[unit.key]
        if not isinstance(raw_text, str):
            raise ValueError(f"{path}: {unit.key} payload is not text")
        raw_bytes = bytes.fromhex("".join(raw_text.split()))
        result[unit.key] = layout_model.validate_assembled_blob(
            unit, raw_bytes, payloads_ready=layout.payloads_ready
        )
    return result


def render_payloads(layout, blobs: dict[str, bytes]) -> str:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError("payload unit set differs from layout")
    lines = [
        "# SHA-locked GNU SH-2E payloads for exact JK08A Live Tuning.",
        "# Each value covers the complete assembly-unit span, including 0xFF fill.",
        "",
        "schema_version = 1",
        "",
        "[units]",
    ]
    for unit in layout.assembly_units:
        blob = layout_model.validate_assembled_blob(
            unit, blobs[unit.key], payloads_ready=layout.payloads_ready
        )
        encoded = blob.hex()
        lines.append(f'{unit.key} = """')
        lines.extend(
            encoded[index : index + 64]
            for index in range(0, len(encoded), 64)
        )
        lines.append('"""')
    return "\n".join(lines) + "\n"


def validate_assembly_sources(layout=None) -> dict[str, common.ParsedSource]:
    layout = layout or layout_model.load_layout()
    if set(SOURCE_LABELS) != set(layout.code_region_by_key):
        raise ValueError(
            "SOURCE_LABELS differs from layout code regions: "
            f"missing={sorted(set(layout.code_region_by_key) - set(SOURCE_LABELS))}; "
            f"extra={sorted(set(SOURCE_LABELS) - set(layout.code_region_by_key))}"
        )
    patches_dir = Path(__file__).resolve().parent
    parsed: dict[str, common.ParsedSource] = {}
    for unit in layout.assembly_units:
        path = patches_dir / unit.source
        parsed_unit = common.parse_source(path, unit.span.start, unit.span.end)
        for statement in parsed_unit.statements:
            if statement.kind != "instruction":
                continue
            mnemonic = statement.text.split()[0].lower()
            if mnemonic not in common.SH7058S_SH2E_MNEMONICS:
                raise ValueError(
                    f"{path}:{statement.line_number}: mnemonic {mnemonic!r} is "
                    "outside the audited SH7058S SH-2E subset"
                )
        common._validate_delay_slots(parsed_unit, allow_tail_restore=True)
        for region_key in unit.code_regions:
            label = SOURCE_LABELS[region_key]
            region = layout.code_region_by_key[region_key]
            actual = parsed_unit.labels.get(label)
            if actual != region.entry:
                actual_str = f"{actual:#010x}" if actual is not None else "None"
                raise ValueError(
                    f"{unit.key}: label {label} at {actual_str}, expected {region.entry:#010x}"
                )
        if unit.instruction_count:
            actual_ic = parsed_unit.instruction_count
            if actual_ic != unit.instruction_count:
                raise ValueError(
                    f"{unit.key}: instruction_count={actual_ic}, expected {unit.instruction_count}"
                )
        if unit.data_bytes:
            actual_db = parsed_unit.data_bytes
            if actual_db != unit.data_bytes:
                raise ValueError(
                    f"{unit.key}: data_bytes={actual_db}, expected {unit.data_bytes}"
                )
        parsed[unit.key] = parsed_unit
    return parsed


def validate_instruction_semantics(
    layout,
    parsed_by_unit: dict[str, common.ParsedSource],
    blobs: dict[str, bytes],
) -> common.InstructionAudit:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError("assembly blob set differs from layout")
    addresses = {
        statement.address
        for parsed in parsed_by_unit.values()
        for statement in parsed.statements
        if statement.kind == "instruction"
    }
    audits = []
    for unit in layout.assembly_units:
        blob = layout_model.validate_assembled_blob(
            unit, blobs[unit.key], payloads_ready=layout.payloads_ready
        )
        audits.append(
            common.validate_source_blob(
                parsed_by_unit[unit.key],
                blob,
                unit.span.start,
                addresses,
                allow_tail_restore=True,
            )
        )
    return common.InstructionAudit(
        instructions=sum(item.instructions for item in audits),
        delayed_transfers=sum(item.delayed_transfers for item in audits),
        pc_relative_references=sum(item.pc_relative_references for item in audits),
        direct_branches=sum(item.direct_branches for item in audits),
        indirect_transfers=sum(item.indirect_transfers for item in audits),
    )
