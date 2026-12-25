"""Static and machine-byte audits for exact JK08A CAN Telemetry v3 sources."""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import target_symbols  # noqa: E402
from patches.can_telemetry import can_telemetry, can_telemetry_profile  # noqa: E402
from patches.can_telemetry import can_telemetry_layout as layout_model  # noqa: E402
from patches.map_switching import map_switching_assembly as common  # noqa: E402
from patches.map_switching import map_switching_layout  # noqa: E402

DEFAULT_PAYLOADS = Path(__file__).with_name("can-telemetry-payloads.toml")
SOURCE_LABELS = {
    "main_wrapper": "telemetry_main_wrapper",
    "knock_wrapper": "telemetry_knock_wrapper",
    "startup_wrapper": "telemetry_startup_wrapper",
    "capture": "telemetry_capture",
    "watch_slot": "telemetry_watch_slot",
    "build_bank": "telemetry_build_bank",
    "knock_margin_wrapper": "telemetry_knock_margin_wrapper",
    "request_frame": "telemetry_request_frame",
    "sle1_isr": "telemetry_sle1_isr",
    "completion": "telemetry_handle_completion",
    "control_dispatch": "telemetry_control_dispatch",
    "hcan1_init_wrapper": "telemetry_hcan1_init_wrapper",
    "control_poll": "telemetry_control_poll",
    "ecu_control": "telemetry_ecu_control_dispatch",
}
ALLOWED_MNEMONICS = common.SH7058S_SH2E_MNEMONICS | {"bsr", "not", "rte"}
IDENTITY_HEADER = can_telemetry_profile.DEFAULT_IDENTITY.name
IDENTITY_STATEMENTS = {
    "capture": (
        "cmp/eq TELEMETRY_PROTOCOL_VERSION,r0",
        ".word TELEMETRY_MAX_BASE_CAN_ID",
        ".word TELEMETRY_SCHEMA_CRC",
    ),
    "control": ("add TELEMETRY_CONTROL_CAN_ID_OFFSET,r0",),
}


@dataclass(frozen=True)
class _ValidationContext:
    layout: layout_model.Layout
    manifest: can_telemetry_profile.Manifest
    identity: dict[str, int]
    expected_words: dict[str, dict[str, int]]
    expected_literals: dict[str, dict[str, int]]
    source_dir: Path
    rom_symbols: Mapping[str, int]


def render_payloads(
    layout: layout_model.Layout,
    blobs: Mapping[str, bytes | bytearray | memoryview],
) -> str:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError(
            f"payload set differs; missing={sorted(expected - set(blobs))}; "
            f"extra={sorted(set(blobs) - expected)}"
        )
    lines = [
        "# SHA-locked GNU SH-2E payloads for exact JK08A CAN Telemetry v3.",
        f"schema_version = {layout.schema_version}",
        "",
        "[units]",
    ]
    for unit in layout.assembly_units:
        blob = layout_model.validate_assembled_blob(unit, blobs[unit.key])
        encoded = blob.hex()
        lines.extend((f'{unit.key} = """',))
        lines.extend(encoded[index : index + 64] for index in range(0, len(encoded), 64))
        lines.append('"""')
    return "\n".join(lines) + "\n"


def load_payloads(
    layout: layout_model.Layout | None = None,
    path: Path | str = DEFAULT_PAYLOADS,
) -> dict[str, bytes]:
    layout = layout or layout_model.load_layout()
    path = Path(path)
    with path.open("rb") as source:
        raw = tomllib.load(source)
    if raw.get("schema_version") != 3 or not isinstance(raw.get("units"), dict):
        raise ValueError(f"{path}: unsupported payload table")
    expected = set(layout.assembly_unit_by_key)
    units = raw["units"]
    if set(units) != expected:
        raise ValueError(
            f"{path}: payload set differs; missing={sorted(expected - set(units))}; "
            f"extra={sorted(set(units) - expected)}"
        )
    result: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        value = units[unit.key]
        if not isinstance(value, str):
            raise ValueError(f"{path}: {unit.key} payload is not text")  # noqa: TRY004
        try:
            blob = bytes.fromhex("".join(value.split()))
        except ValueError as error:
            raise ValueError(f"{path}: {unit.key} payload is not hexadecimal") from error
        result[unit.key] = layout_model.validate_assembled_blob(unit, blob)
    return result


def _instructions(parsed: common.ParsedSource) -> list[common.SourceStatement]:
    return [item for item in parsed.statements if item.kind == "instruction"]


def _texts(parsed: common.ParsedSource) -> list[str]:
    return [item.text.lower() for item in _instructions(parsed)]


def _contains(texts: Sequence[str], sequence: Sequence[str]) -> bool:
    return any(
        texts[index : index + len(sequence)] == sequence
        for index in range(len(texts) - len(sequence) + 1)
    )


def _validate_instruction_forms(parsed: common.ParsedSource) -> None:
    for statement in _instructions(parsed):
        mnemonic = statement.text.split(None, 1)[0].lower()
        if mnemonic not in ALLOWED_MNEMONICS:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: "
                f"{mnemonic} is outside the audited SH7058S SH-2E subset"
            )


def _expected_long_literals() -> dict[str, dict[str, int]]:
    return {
        "wrappers": {
            "telemetry_main_stock": 0x00020DFE,
            "telemetry_control_poll_entry": 0x000D4E80,
            "telemetry_capture_entry": 0x000D4340,
            "telemetry_knock_state": 0xFFFF5E00,
            "telemetry_knock_count": 0xFFFF2142,
            "telemetry_knock_mask": 0xFFFF2150,
            "telemetry_knock_stock": 0x000493E8,
            "telemetry_startup_state": 0xFFFF5E00,
            "telemetry_startup_stock": 0x000D38A0,
            "telemetry_startup_margin_latch": 0xFFFF5E10,
        },
        "capture": {
            "telemetry_capture_config": 0x000D4E00,
            "telemetry_capture_state": 0xFFFF5E00,
            "telemetry_capture_bank_a": 0xFFFF5E20,
            "telemetry_capture_bank_b": 0xFFFF5E68,
            "telemetry_config_integrity": 0x54454C33,
            "telemetry_watch_window_start": 0x00FF0000,
            "telemetry_watch_window_end": 0x00FFC000,
            "telemetry_watch_page_low": 0xFFFE8000,
            "telemetry_watch_page_high": 0xFFFF0000,
            "telemetry_crc_poly": 0x10210000,
            "telemetry_build_config": 0x000D4E00,
            "telemetry_frame_table": 0x000D4C00,
            "telemetry_margin_stock": 0x0004A238,
            "telemetry_margin_selector": 0x00008B3D,
            "telemetry_margin_channel_alternate": 0xFFFF2143,
            "telemetry_margin_channel_primary": 0xFFFF11DE,
            "telemetry_margin_metric": 0xFFFF21D8,
            "telemetry_margin_threshold": 0xFFFF2144,
            "telemetry_margin_bias": 0x80000000,
            "telemetry_margin_latch": 0xFFFF5E10,
            "telemetry_request_state": 0xFFFF5E00,
            "telemetry_request_bank_a_literal": 0xFFFF5E20,
            "telemetry_request_bank_b": 0xFFFF5E68,
            "telemetry_mailbox_ctrl": 0xFFFFDC40,
            "telemetry_txpr1": 0xFFFFD820,
            "telemetry_watch_ram": 0xFFFF5EB0,
        },
        "completion": {
            "telemetry_isr_txack1": 0xFFFFD830,
            "telemetry_isr_aback1": 0xFFFFD838,
            "telemetry_isr_irr1": 0xFFFFD808,
            "telemetry_stock_activity_state": 0xFFFFA56F,
            "telemetry_stock_mailbox28_complete": 0x000C6B68,
            "telemetry_completion_state": 0xFFFF5E00,
            "telemetry_completion_txack1": 0xFFFFD830,
            "telemetry_completion_aback1": 0xFFFFD838,
            "telemetry_completion_irr1": 0xFFFFD808,
            "telemetry_completion_request_frame": 0x000D46D0,
            "telemetry_cmd_watch_ram": 0xFFFF5EB0,
            "telemetry_cmd_slot_check": 0x000D4470,
        },
        "control": {
            "telemetry_control_stock_hcan1_init": 0x000C338A,
            "telemetry_control_config_valid_init": 0x000D4400,
            "telemetry_control_mailbox31": 0xFFFFDCE0,
            "telemetry_control_rxpr1": 0xFFFFD840,
            "telemetry_control_rfpr1": 0xFFFFD848,
            "telemetry_control_mbimr1": 0xFFFFD850,
            "telemetry_control_umsr1": 0xFFFFD858,
            "telemetry_control_rxpr1_poll": 0xFFFFD840,
            "telemetry_control_rfpr1_poll": 0xFFFFD848,
            "telemetry_control_umsr1_poll": 0xFFFFD858,
            "telemetry_control_mailbox31_poll": 0xFFFFDCE0,
            "telemetry_control_state": 0xFFFF5E00,
            "telemetry_control_watch_ram": 0xFFFF5EB0,
            "telemetry_control_config_poll": 0x000D4E00,
            "telemetry_control_config_valid_poll": 0x000D4400,
            "telemetry_control_crc_entry": 0x000D44C0,
            "telemetry_control_dispatch_entry": 0x000D49F0,
            "telemetry_control_ecu_entry": 0x000D5040,
        },
        "ecu_control": {
            "ecu_ctrl_cf_ram": 0xFFFF6000,
            "ecu_ctrl_limiter_commit": 0x000D3660,
            "ecu_ctrl_lc_cfg": 0x000D6320,
            "ecu_ctrl_lc_magic": 0x4C434346,
            "ecu_ctrl_lc_validator": 0x000D9200,
            "ecu_ctrl_lc_state": 0xFFFF5D40,
            "ecu_ctrl_sel_ram": 0xFFFF5D00,
            "ecu_ctrl_lc_live_adj": 0xFFFF6120,
            "ecu_ctrl_mscf_cfg": 0x000D6800,
            "ecu_ctrl_cf_validate": 0x000D6AE8,
            "ecu_ctrl_cf_accel": 0x000D6D5C,
            "ecu_ctrl_cf_stat": 0x000D6D1C,
            "ecu_ctrl_ri_cfg": 0x000D8000,
            "ecu_ctrl_ri_magic": 0x52494346,
            "ecu_ctrl_ri_can_cmd": 0xFFFF622B,
        },
    }


def _manifest_identity(manifest: can_telemetry_profile.Manifest) -> dict[str, int]:
    return {
        "magic": can_telemetry.CONFIG_MAGIC,
        "version": can_telemetry.CONFIG_VERSION,
        "can_id_max": can_telemetry.MAX_BASE_CAN_ID,
        "crc16": manifest.schema_crc16,
    }


def _expected_word_literals(identity: Mapping[str, int]) -> dict[str, dict[str, int]]:
    return {
        "capture": {
            "telemetry_config_magic": identity["magic"],
            "telemetry_config_can_id_max": identity["can_id_max"],
            "telemetry_config_crc": identity["crc16"],
        },
    }


def _validate_identity_symbols(source: str, unit_key: str) -> None:
    lines = {common.strip_comment(line).strip() for line in source.splitlines()}
    for statement in (f'.include "{IDENTITY_HEADER}"', *IDENTITY_STATEMENTS[unit_key]):
        if statement not in lines:
            raise ValueError(
                f"{unit_key}: configuration guard lacks {statement}, the "
                f"identity of generated {IDENTITY_HEADER}"
            )


def _validate_wrappers(parsed: common.ParsedSource) -> None:
    texts = _texts(parsed)
    if texts[:13] != [
        "sts.l pr,@-r15",
        "mov.l @(telemetry_main_stock,pc),r0",
        "jsr @r0",
        "nop",
        "mov.l @(telemetry_control_poll_entry,pc),r0",
        "jsr @r0",
        "nop",
        "mov.l @(telemetry_capture_entry,pc),r0",
        "jsr @r0",
        "nop",
        "lds.l @r15+,pr",
        "rts",
        "nop",
    ]:
        raise ValueError("main telemetry wrapper ABI differs")
    if (
        texts.count("jsr @r0") != 4
        or texts.count("lds.l @r15+,pr") != 2
        or texts.count("jmp @r0") != 1
    ):
        raise ValueError("wrapper call, tail-jump, or PR preservation count differs")
    if "mov #0x68,r2" not in texts:
        raise ValueError("startup does not clear exactly 416 active RAM bytes (0x68 longs)")


def _validate_capture(parsed: common.ParsedSource) -> None:
    texts = _texts(parsed)
    if texts[0] != "sts.l pr,@-r15":
        raise ValueError("capture entry does not preserve PR")
    if texts.count("bsr telemetry_build_bank") != 2:
        raise ValueError("capture bank-build publication paths differ")
    if texts.count("bsr telemetry_request_frame") != 1:
        raise ValueError("capture idle-start path differs")
    if texts.count("mov.w r0,@r1") != 1:
        raise ValueError("request path must write TXPR exactly once")
    if not _contains(
        texts,
        [
            "mov.l @(telemetry_mailbox_ctrl,pc),r5",
            "mov.w @r4+,r0",
            "mov.w r0,@r5",
            "add 0x8,r5",
        ],
    ):
        raise ValueError("request_frame must reprogram mailbox CONTROL0 before copying data")
    for required in (
        "telemetry_capture_due",
        "telemetry_capture_busy_bank",
        "telemetry_capture_idle",
        "telemetry_watch_slot",
        "telemetry_crc16",
        "telemetry_build_bank",
        "telemetry_emit_core_frame",
        "telemetry_build_margin_rearm_loop",
        "telemetry_knock_margin_wrapper",
        "telemetry_request_frame",
        "telemetry_build_watch",
        "telemetry_build_watch_corrupt",
    ):
        if required not in parsed.labels:
            raise ValueError(f"capture lacks {required}")


def _validate_completion(parsed: common.ParsedSource) -> None:
    texts = _texts(parsed)
    prologue = [f"mov.l r{index},@-r15" for index in range(8)] + ["sts.l pr,@-r15"]
    epilogue = (
        ["lds.l @r15+,pr"]
        + [f"mov.l @r15+,r{index}" for index in range(7, -1, -1)]
        + ["rte", "nop"]
    )
    if texts[:9] != prologue:
        raise ValueError("SLE1 handler register prologue differs")
    restore = texts.index("lds.l @r15+,pr")
    if texts[restore : restore + len(epilogue)] != epilogue:
        raise ValueError("SLE1 handler exception epilogue differs")
    if texts.count("rte") != 1:
        raise ValueError("SLE1 handler must execute rte exactly once")
    if texts.count("mov.w r5,@r6") != 2 or texts.count("mov.w r5,@r4") != 2:
        raise ValueError("mailbox 28 and mailbox 26 acknowledgment counts differ")
    for required in (
        "telemetry_queue_corrupt",
        "telemetry_control_dispatch",
        "telemetry_cmd_watch_slot",
        "telemetry_cmd_watch_commit",
        "telemetry_cmd_fail",
    ):
        if required not in parsed.labels:
            raise ValueError(f"completion lacks {required}")


def _validate_control(parsed: common.ParsedSource) -> None:
    texts = _texts(parsed)
    if texts[:5] != [
        "sts.l pr,@-r15",
        "mov.l @(telemetry_control_stock_hcan1_init,pc),r0",
        "jsr @r0",
        "nop",
        "mov.l r0,@-r15",
    ]:
        raise ValueError("HCAN1 initialization wrapper ABI differs")
    if texts.count("mov.w r0,@(0x4,r1)") != 1:
        raise ValueError("mailbox 31 receive mode must be committed exactly once")
    if texts.count("mov.w r2,@r3") != 6:
        raise ValueError("control poll must clear RXPR, RFPR, UMSR on both paths")
    if texts.count("tst 0x8,r0") != 1:
        raise ValueError("control poll must reject extended ID frames")
    if not _contains(
        texts,
        [
            "mov.w @(0x8,r4),r0",
            "shll16 r0",
            "mov r0,r1",
            "mov.w @(0xa,r4),r0",
            "extu.w r0,r0",
            "or r0,r1",
            "mov.w @(0xc,r4),r0",
            "shll16 r0",
            "mov r0,r5",
            "mov.w @(0xe,r4),r0",
            "extu.w r0,r0",
            "or r0,r5",
            "mov r1,r4",
        ],
    ):
        raise ValueError("control poll must read HCAN-II MB31 data via 16-bit mov.w accesses")
    for text in texts:
        if text.startswith("mov.l @(0x") and ",r4)," in text:
            raise ValueError(f"prohibited 32-bit mov.l on HCAN-II MB31: {text}")
    for required in (
        "telemetry_control_init_return",
        "telemetry_control_poll_data",
        "telemetry_control_poll_clear",
        "telemetry_control_start",
        "telemetry_control_stop",
        "telemetry_control_autostart",
        "telemetry_control_watch_clear",
        "telemetry_control_ecu_dispatch",
        "telemetry_control_record_status",
    ):
        if required not in parsed.labels:
            raise ValueError(f"control unit lacks {required}")


def _validate_ecu_control(parsed: common.ParsedSource) -> None:
    texts = _texts(parsed)
    if texts[:5] != [
        "sts.l pr,@-r15",
        "mov.l r8,@-r15",
        "mov.l r9,@-r15",
        "mov.l r10,@-r15",
        "mov.l r11,@-r15",
    ]:
        raise ValueError("ecu_control prologue ABI differs")
    if texts[-7:] != [
        "mov.l @r15+,r11",
        "mov.l @r15+,r10",
        "mov.l @r15+,r9",
        "mov.l @r15+,r8",
        "lds.l @r15+,pr",
        "rts",
        "nop",
    ]:
        raise ValueError("ecu_control epilogue ABI differs")
    for required in (
        "telemetry_ecu_control_dispatch",
        "ecu_ctrl_map_select",
        "ecu_ctrl_launch_adj",
        "ecu_ctrl_rot_idle",
        "ecu_ctrl_ok",
        "ecu_ctrl_arg_err",
        "ecu_ctrl_commit_err",
        "ecu_ctrl_return",
    ):
        if required not in parsed.labels:
            raise ValueError(f"ecu_control unit lacks {required}")


def _validate_unit_semantics(
    unit_key: str,
    source: str,
    parsed: common.ParsedSource,
    ctx: _ValidationContext,
) -> None:
    if unit_key == "wrappers":
        _validate_wrappers(parsed)
    elif unit_key == "capture":
        _validate_capture(parsed)
        _validate_identity_symbols(source, unit_key)
        if not _contains(
            _texts(parsed),
            [
                "mov.b @(0x2,r4),r0",
                f"cmp/eq 0x{ctx.identity['version']:x},r0",
            ],
        ):
            raise ValueError("capture: protocol version guard differs from the manifest")
    elif unit_key == "completion":
        _validate_completion(parsed)
    elif unit_key == "control":
        _validate_control(parsed)
        _validate_identity_symbols(source, unit_key)
    elif unit_key == "ecu_control":
        _validate_ecu_control(parsed)
    elif unit_key == "tables":
        expected = can_telemetry_profile.render_tables(ctx.manifest)
        if not ctx.layout.source_text_by_unit and source != expected:
            raise ValueError("generated table source differs")
    else:
        raise ValueError(f"{unit_key}: no source validator is registered")


def _validate_unit(
    unit: map_switching_layout.AssemblyUnit,
    ctx: _ValidationContext,
) -> common.ParsedSource:
    source_path = ctx.source_dir / unit.source
    source = ctx.layout.source_text_by_unit.get(unit.key)
    if source is None:
        source = source_path.read_text(encoding="utf-8")
    parsed = common.parse_source_text(
        source, source_path, unit.span.start, unit.span.end, symbols=ctx.rom_symbols
    )
    _validate_instruction_forms(parsed)
    common.validate_delay_slots(parsed, allow_tail_restore=False)
    if parsed.instruction_count != unit.instruction_count:
        raise ValueError(
            f"{unit.key}: source has {parsed.instruction_count} instructions, "
            f"expected {unit.instruction_count}"
        )
    if parsed.data_bytes != unit.data_bytes:
        raise ValueError(
            f"{unit.key}: source has {parsed.data_bytes} data bytes, expected {unit.data_bytes}"
        )
    for key in unit.code_regions:
        label = SOURCE_LABELS[key]
        if parsed.labels.get(label) != ctx.layout.code_region_by_key[key].entry:
            raise ValueError(f"{unit.key}: {label} entry differs")
    if unit.key != "tables" and common.long_literals(parsed) != ctx.expected_literals[unit.key]:
        raise ValueError(f"{unit.key}: long literal contract differs")
    if unit.key in ctx.expected_words:
        published = common.word_literals(parsed)
        carried = {label: published.get(label) for label in ctx.expected_words[unit.key]}
        if carried != ctx.expected_words[unit.key]:
            raise ValueError(f"{unit.key}: wire identity literals differ from the manifest")
    _validate_unit_semantics(unit.key, source, parsed, ctx)
    return parsed


def validate_assembly_sources(
    layout: layout_model.Layout | None = None,
) -> dict[str, common.ParsedSource]:
    layout = layout or layout_model.load_layout()
    can_telemetry_profile.generate(check=True)
    manifest = can_telemetry_profile.load_manifest()
    identity = _manifest_identity(manifest)
    ctx = _ValidationContext(
        layout=layout,
        manifest=manifest,
        identity=identity,
        expected_words=_expected_word_literals(identity),
        expected_literals=layout.source_literal_by_unit or _expected_long_literals(),
        source_dir=layout_model.DEFAULT_MANIFEST.parent,
        rom_symbols=target_symbols.symbols_for_rom(layout.rom),
    )
    return {unit.key: _validate_unit(unit, ctx) for unit in layout.assembly_units}


def validate_instruction_semantics(
    layout: layout_model.Layout,
    parsed_by_unit: Mapping[str, common.ParsedSource],
    blobs: Mapping[str, bytes | bytearray | memoryview],
) -> common.InstructionAudit:
    expected = set(layout.assembly_unit_by_key)
    if set(blobs) != expected:
        raise ValueError("assembly blob set differs from the layout")
    addresses = {
        statement.address
        for parsed in parsed_by_unit.values()
        for statement in parsed.statements
        if statement.kind == "instruction"
    }
    audits = []
    for unit in layout.assembly_units:
        blob = layout_model.validate_assembled_blob(unit, blobs[unit.key])
        audits.append(
            common.validate_source_blob(
                parsed_by_unit[unit.key],
                blob,
                unit.span.start,
                addresses,
                allow_tail_restore=False,
            )
        )
    return common.InstructionAudit(
        instructions=sum(item.instructions for item in audits),
        delayed_transfers=sum(item.delayed_transfers for item in audits),
        pc_relative_references=sum(item.pc_relative_references for item in audits),
        direct_branches=sum(item.direct_branches for item in audits),
        indirect_transfers=sum(item.indirect_transfers for item in audits),
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payloads", type=Path, default=DEFAULT_PAYLOADS)
    args = parser.parse_args(argv)
    layout = layout_model.load_layout()
    parsed = validate_assembly_sources(layout)
    blobs = load_payloads(layout, args.payloads)
    audit = validate_instruction_semantics(layout, parsed, blobs)
    print(
        "status=PASS"
        f" units={len(parsed)}"
        f" instructions={audit.instructions}"
        f" data_bytes={layout.assembled_data_bytes}"
        f" delayed_transfers={audit.delayed_transfers}"
    )


if __name__ == "__main__":
    main()
