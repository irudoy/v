"""Static source parser, SH-2E mnemonic auditor, and payload manifest helpers
for exact JK08A Live Tuning (`LTCF` v1).
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches.live_tuning import live_tuning_layout as layout_model  # noqa: E402
from patches.map_switching import map_switching_assembly as common  # noqa: E402

if TYPE_CHECKING:
    from patches.map_switching import map_switching_layout

DEFAULT_PAYLOADS = Path(__file__).with_name("live-tuning-payloads.toml")
ME3B_PAYLOADS = Path(__file__).with_name("live-tuning-1me3b-payloads.toml")
PAYLOADS_BY_ROM = {
    "JK08A": DEFAULT_PAYLOADS,
    "JK00A": DEFAULT_PAYLOADS,
    "JK03A": DEFAULT_PAYLOADS,
    "JK03B": DEFAULT_PAYLOADS,
    "1ME3B": ME3B_PAYLOADS,
}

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

ME3B_SOURCE_LABELS = {
    name: name
    for name in (
        "lt_exp2d_28ac0",
        "lt_exp2d_28c30",
        "lt_exp2d_28c8c",
        "lt_exp2d_28e10",
        "lt_exp2d_28ff0",
        "lt_exp2d_291dc",
        "lt_exp2d_293d8",
        "lt_exp2d_295f4",
        "lt_exp2d_298b4",
        "lt_exp2d_29ba8",
        "lt_exp2d_29ec0",
        "lt_exp2d_2a0b4",
        "lt_exp2d_2a388",
        "lt_exp2d_2a6b4",
        "lt_exp2d_2b3b0",
        "lt_exp2d_2b5a4",
        "lt_exp2d_2b878",
        "lt_exp2d_common",
        "lt_exp1d_2ac9c",
        "lt_exp1d_2ad6c",
        "lt_exp1d_2aeac",
        "lt_exp1d_2af88",
        "lt_exp1d_2b0d4",
        "lt_exp1d_2b1f0",
        "lt_exp1d_2bbf8",
        "lt_exp1d_2bcd4",
        "lt_exp1d_2be20",
        "lt_exp1d_common",
        "lt_r4_288b4",
        "lt_r4_289a8",
        "lt_r4_289cc",
        "lt_r4_2a9a4",
        "lt_r4_2a9f4",
        "lt_r4_2aa48",
        "lt_r4_2aa98",
        "lt_r4_2aaec",
        "lt_r4_2ab40",
        "lt_r4_2ab98",
        "lt_r4_2abec",
        "lt_r4_2ac3c",
        "lt_r4_2bba4",
        "lt_r4_common",
        "lt_startup_wrapper",
        "lt_early_ram_init",
        "lt_warm_ram_init",
        "lt_hcan1_init_wrapper",
        "lt_main_wrapper",
        "lt_sle1_isr",
        "lt_mb26_submit",
        "lt_crc16_ccitt",
        "lt_control_dispatch",
    )
}


def default_payloads_for_rom(rom: str) -> Path:
    key = str(rom).upper()
    if key not in PAYLOADS_BY_ROM:
        raise ValueError(f"unsupported Live Tuning ROM {rom!r}")
    return PAYLOADS_BY_ROM[key]


def source_labels_for_rom(rom: str) -> dict[str, str]:
    key = str(rom).upper()
    if key in ("JK08A", "JK00A", "JK03A", "JK03B"):
        return SOURCE_LABELS
    if key == "1ME3B":
        return ME3B_SOURCE_LABELS
    raise ValueError(f"unsupported Live Tuning ROM {rom!r}")


def load_payloads(
    layout: layout_model.Layout | None = None,
    path: str | Path | None = None,
) -> dict[str, bytes]:
    layout = layout or layout_model.load_layout()
    resolved_path = default_payloads_for_rom(layout.rom) if path is None else Path(path)
    with resolved_path.open("rb") as source:
        document = tomllib.load(source)
    keys = set(document)
    if not ({"schema_version", "units"} <= keys <= {"schema_version", "payloads_ready", "units"}):
        raise ValueError(
            f"{resolved_path}: expected only schema_version, optional payloads_ready, and units"
        )
    if document["schema_version"] != 1:
        raise ValueError(f"{resolved_path}: unsupported schema_version")
    doc_ready = document.get("payloads_ready", True)
    if type(doc_ready) is not bool:
        raise ValueError(f"{resolved_path}: payloads_ready must be a boolean")
    if layout.payloads_ready and not doc_ready:
        raise ValueError(
            f"{resolved_path}: payloads_ready=False while layout requires locked payloads"
        )
    units_raw = document["units"]
    expected = set(layout.assembly_unit_by_key)
    if not isinstance(units_raw, dict) or set(units_raw) != expected:
        raise ValueError(f"{resolved_path}: payload unit set differs from layout")
    result: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        raw_text = units_raw[unit.key]
        if not isinstance(raw_text, str):
            raise ValueError(f"{resolved_path}: {unit.key} payload is not text")  # noqa: TRY004
        raw_bytes = bytes.fromhex("".join(raw_text.split()))
        result[unit.key] = layout_model.validate_assembled_blob(
            unit, raw_bytes, payloads_ready=layout.payloads_ready
        )
    return result


def render_payloads(layout: layout_model.Layout, blobs: dict[str, bytes]) -> str:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError("payload unit set differs from layout")
    lines = [
        f"# SHA-locked GNU SH-2E payloads for exact {layout.rom} Live Tuning.",
        "# Each value covers the complete assembly-unit span, including 0xFF fill.",
        "",
        "schema_version = 1",
    ]
    if not layout.payloads_ready:
        lines.append("payloads_ready = false")
    lines.extend(["", "[units]"])
    for unit in layout.assembly_units:
        blob = layout_model.validate_assembled_blob(
            unit, blobs[unit.key], payloads_ready=layout.payloads_ready
        )
        encoded = blob.hex()
        lines.append(f'{unit.key} = """')
        lines.extend(encoded[index : index + 64] for index in range(0, len(encoded), 64))
        lines.append('"""')
    return "\n".join(lines) + "\n"


def _expected_standalone_ctrl0_literals(layout: layout_model.Layout) -> dict[str, int]:
    if layout.can is None:
        raise ValueError(f"{layout.rom}: standalone_can layout missing [can] config")
    return {
        "lt_init_ctrl0_rx": layout.can.control_can_id << 4,
        "lt_init_ctrl0_tx": layout.can.response_can_id << 4,
        "lt_submit_ctrl0_tx": layout.can.response_can_id << 4,
    }


def validate_standalone_can_literals(
    layout: layout_model.Layout,
    parsed_wrappers: common.ParsedSource,
    blob: bytes | None = None,
) -> None:
    if not layout.standalone_can:
        return
    can_cfg = layout.can
    if can_cfg is None:
        raise ValueError(f"{layout.rom}: standalone_can layout missing [can] config")
    expected = _expected_standalone_ctrl0_literals(layout)
    unit = layout.assembly_unit_by_key["wrappers"]
    stmts = parsed_wrappers.statement_by_address
    for label, expected_word in expected.items():
        addr = parsed_wrappers.labels.get(label)
        if addr is None:
            raise ValueError(f"wrappers: missing standalone CAN literal label {label}")
        stmt = stmts.get(addr)
        if stmt is None or stmt.kind != "word" or stmt.size != 2:
            raise ValueError(
                f"wrappers: label {label} at {addr:#010x} must be a single .word literal"
            )
        source_word = int(stmt.text, 0)
        if source_word != expected_word:
            raise ValueError(
                f"wrappers: {label} source literal {source_word:#06x} != "
                f"expected {expected_word:#06x} for base_can_id={can_cfg.base_can_id:#05x}"
            )
        if blob is not None:
            offset = addr - unit.span.start
            blob_word = int.from_bytes(blob[offset : offset + 2], "big")
            if blob_word != expected_word:
                raise ValueError(
                    f"wrappers: {label} payload literal {blob_word:#06x} != "
                    f"expected {expected_word:#06x} for base_can_id={can_cfg.base_can_id:#05x}"
                )


def _validate_unit_source(
    unit: map_switching_layout.AssemblyUnit,
    layout: layout_model.Layout,
    source_labels: dict[str, str],
    patches_dir: Path,
) -> common.ParsedSource:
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
    common.validate_delay_slots(parsed_unit, allow_tail_restore=True)
    for region_key in unit.code_regions:
        label = source_labels[region_key]
        region = layout.code_region_by_key[region_key]
        actual = parsed_unit.labels.get(label)
        if actual != region.entry:
            actual_str = f"{actual:#010x}" if actual is not None else "None"
            raise ValueError(
                f"{unit.key}: label {label} at {actual_str}, expected {region.entry:#010x}"
            )
    if unit.instruction_count and parsed_unit.instruction_count != unit.instruction_count:
        raise ValueError(
            f"{unit.key}: instruction_count={parsed_unit.instruction_count}, "
            f"expected {unit.instruction_count}"
        )
    if unit.data_bytes and parsed_unit.data_bytes != unit.data_bytes:
        raise ValueError(
            f"{unit.key}: data_bytes={parsed_unit.data_bytes}, expected {unit.data_bytes}"
        )
    return parsed_unit


def validate_assembly_sources(
    layout: layout_model.Layout | None = None,
) -> dict[str, common.ParsedSource]:
    layout = layout or layout_model.load_layout()
    source_labels = source_labels_for_rom(layout.rom)
    if set(source_labels) != set(layout.code_region_by_key):
        raise ValueError(
            "SOURCE_LABELS differs from layout code regions: "
            f"missing={sorted(set(layout.code_region_by_key) - set(source_labels))}; "
            f"extra={sorted(set(source_labels) - set(layout.code_region_by_key))}"
        )
    patches_dir = Path(__file__).resolve().parent
    parsed: dict[str, common.ParsedSource] = {
        unit.key: _validate_unit_source(unit, layout, source_labels, patches_dir)
        for unit in layout.assembly_units
    }
    if layout.standalone_can:
        validate_standalone_can_literals(layout, parsed["wrappers"])
    return parsed


def validate_instruction_semantics(
    layout: layout_model.Layout,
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
    if layout.standalone_can:
        validate_standalone_can_literals(layout, parsed_by_unit["wrappers"], blobs["wrappers"])
    return common.InstructionAudit(
        instructions=sum(item.instructions for item in audits),
        delayed_transfers=sum(item.delayed_transfers for item in audits),
        pc_relative_references=sum(item.pc_relative_references for item in audits),
        direct_branches=sum(item.direct_branches for item in audits),
        indirect_transfers=sum(item.indirect_transfers for item in audits),
    )
