"""Static contract checks for the JK08A map-switching SH assembly slices.

Ghidra remains the assembler and round-trip decoder. This module checks the
source-level address, ABI, literal, region-ownership, and delay-slot contract.
For SHA-locked Ghidra blobs it also decodes every control transfer and every
PC-relative reference independently from the machine word. It never assembles
code or writes a ROM.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import target_symbols  # noqa: E402
from patches.map_switching._map_switching_assembly_literals import (  # noqa: E402
    _expected_long_literals,
)
from patches.map_switching._map_switching_assembly_parse import (  # noqa: E402
    ALLOWED_REGISTERS,
    CONTROL_RE,
    DEFINE_RE,
    DELAYED_CONTROL_MNEMONICS,
    DIRECT_BRANCH_MNEMONICS,
    DIRECTIVE_EXPR_RE,
    EQU_RE,
    IF_RE,
    INCLUDE_DIR,
    INCLUDE_RE,
    INDIRECT_CONTROL_MNEMONICS,
    LABEL_RE,
    PC_RELATIVE_RE,
    REGISTER_RE,
    SH7058S_SH2E_MNEMONICS,
    SYMBOL_RE,
    InstructionAudit,
    ParsedSource,
    SourceStatement,
    _header_symbols,
    _long_literals,
    _number,
    _strip_comment,
    _validate_sh7058s_instruction_subset,
    _word_literals,
    expand_c_includes,
    expand_includes,
    parse_source,
    parse_source_text,
)
from patches.map_switching._map_switching_assembly_units import (  # noqa: E402
    _validate_cruise_free_feedback,
    _validate_cruise_free_menu,
    _validate_cruise_free_selector,
    _validate_eeprom_persistence,
    _validate_feedback_engine,
    _validate_feedback_wrapper,
    _validate_ignition_state_adapter,
    _validate_limiter_commit,
    _validate_registers_and_control_flow,
    _validate_secondary_cvtc_adapter,
    _validate_selector_host,
    _validate_startup_wrapper,
)
from patches.map_switching.map_switching_layout import (  # noqa: E402
    DEFAULT_MANIFEST,
    VQ37_VARIANTS,
    AssemblyUnit,
    Layout,
    load_layout,
    validate_assembled_blob,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

header_symbols = _header_symbols
strip_comment = _strip_comment
long_literals = _long_literals
word_literals = _word_literals

__all__ = [
    "ALLOWED_REGISTERS",
    "CONTROL_RE",
    "DEFAULT_MANIFEST",
    "DEFINE_RE",
    "DELAYED_CONTROL_MNEMONICS",
    "DIRECTIVE_EXPR_RE",
    "DIRECT_BRANCH_MNEMONICS",
    "EQU_RE",
    "IF_RE",
    "INCLUDE_DIR",
    "INCLUDE_RE",
    "INDIRECT_CONTROL_MNEMONICS",
    "LABEL_RE",
    "PC_RELATIVE_RE",
    "REGISTER_RE",
    "ROOT",
    "SH7058S_SH2E_MNEMONICS",
    "SYMBOL_RE",
    "VQ37_VARIANTS",
    "InstructionAudit",
    "ParsedSource",
    "SourceStatement",
    "expand_c_includes",
    "expand_includes",
    "header_symbols",
    "load_layout",
    "long_literals",
    "main",
    "parse_source",
    "parse_source_text",
    "strip_comment",
    "validate_assembled_blob",
    "validate_assembly_sources",
    "validate_delay_slots",
    "validate_instruction_semantics",
    "validate_source_blob",
    "word_literals",
]


def _mnemonic(statement: SourceStatement) -> str:
    return statement.text.split(None, 1)[0].lower()


def _sign_extend(value: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


def _source_target(parsed: ParsedSource, statement: SourceStatement) -> int:
    operand = statement.text.split(None, 1)[1].strip()
    if operand in parsed.labels:
        return parsed.labels[operand]
    try:
        return _number(operand)
    except ValueError as error:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: unresolved control-flow target {operand!r}"
        ) from error


def validate_delay_slots(parsed: ParsedSource, *, allow_tail_restore: bool = False) -> None:
    """Require an audited instruction after every delayed SH-2E transfer."""
    statements = parsed.statement_by_address
    for statement in parsed.statements:
        if statement.kind != "instruction" or _mnemonic(statement) not in DELAYED_CONTROL_MNEMONICS:
            continue
        slot = statements.get(statement.address + 2)
        safe_tail_restore = (
            allow_tail_restore
            and statement.text.lower() == "jmp @r0"
            and slot is not None
            and slot.kind == "instruction"
            and slot.text.lower() == "mov.l @r15+,r0"
        )
        if (
            slot is None
            or slot.kind != "instruction"
            or (slot.text.lower() != "nop" and not safe_tail_restore)
        ):
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: "
                f"{_mnemonic(statement).upper()} delay slot is not NOP"
            )


_validate_delay_slots = validate_delay_slots


def _validate_direct_branch_encoding(
    parsed: ParsedSource,
    statement: SourceStatement,
    word: int,
) -> int:
    mnemonic = _mnemonic(statement)
    if mnemonic in {"bra", "bsr"}:
        expected_prefix = 0xA000 if mnemonic == "bra" else 0xB000
        if word & 0xF000 != expected_prefix:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: {mnemonic.upper()} "
                f"machine word is {word:#06x}"
            )
        displacement = _sign_extend(word & 0x0FFF, 12)
    else:
        prefixes = {
            "bt": 0x8900,
            "bf": 0x8B00,
            "bt/s": 0x8D00,
            "bf/s": 0x8F00,
        }
        if word & 0xFF00 != prefixes[mnemonic]:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: {mnemonic.upper()} "
                f"machine word is {word:#06x}"
            )
        displacement = _sign_extend(word & 0x00FF, 8)
    actual = statement.address + 4 + displacement * 2
    expected = _source_target(parsed, statement)
    if actual != expected:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: {mnemonic.upper()} "
            f"targets {actual:#x}, expected {expected:#x}"
        )
    return actual


def _register_number(text: str, prefix: str) -> int:
    match = re.fullmatch(
        re.escape(prefix) + r"\s+@?r(?P<register>1[0-5]|[0-9])",
        text,
        re.IGNORECASE,
    )
    if match is None:
        raise ValueError(f"invalid {prefix.upper()} register operand: {text}")
    return int(match.group("register"))


def _validate_indirect_control_encoding(
    parsed: ParsedSource,
    statement: SourceStatement,
    word: int,
) -> None:
    mnemonic = _mnemonic(statement)
    text = statement.text.lower()
    if mnemonic == "rts":
        expected = 0x000B
    elif mnemonic == "rte":
        expected = 0x002B
    else:
        register = _register_number(text, mnemonic)
        suffixes = {
            "braf": 0x0023,
            "bsrf": 0x0003,
            "jmp": 0x402B,
            "jsr": 0x400B,
        }
        expected = suffixes[mnemonic] | register << 8
    if word != expected:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: {mnemonic.upper()} "
            f"machine word is {word:#06x}, expected {expected:#06x}"
        )


def _decode_pc_relative_target(
    parsed: ParsedSource,
    statement: SourceStatement,
    word: int,
    mnemonic: str,
    register: int,
) -> tuple[int, str | None]:
    displacement = word & 0xFF
    if mnemonic == "mov.w":
        if word & 0xF000 != 0x9000 or (word >> 8) & 0xF != register:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: MOV.W PC-relative "
                f"machine word is {word:#06x}"
            )
        return statement.address + 4 + displacement * 2, "word"
    if mnemonic == "mov.l":
        if word & 0xF000 != 0xD000 or (word >> 8) & 0xF != register:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: MOV.L PC-relative "
                f"machine word is {word:#06x}"
            )
        return ((statement.address + 4) & ~3) + displacement * 4, "long"
    if word & 0xFF00 != 0xC700 or register != 0:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: MOVA PC-relative machine word is {word:#06x}"
        )
    return ((statement.address + 4) & ~3) + displacement * 4, None


def _validate_pc_relative_encoding(
    parsed: ParsedSource,
    statement: SourceStatement,
    word: int,
) -> bool:
    match = PC_RELATIVE_RE.fullmatch(statement.text)
    if match is None:
        return False
    label = match.group("label")
    if label not in parsed.labels:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: unresolved PC-relative label {label!r}"
        )
    mnemonic = _mnemonic(statement)
    register = int(match.group("register")[1:])
    actual, expected_kind = _decode_pc_relative_target(parsed, statement, word, mnemonic, register)
    expected = parsed.labels[label]
    if actual != expected:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: PC-relative reference "
            f"resolves to {actual:#x}, expected {expected:#x}"
        )
    target = parsed.statement_by_address.get(expected)
    if expected_kind is not None and (target is None or target.kind != expected_kind):
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: PC-relative {mnemonic} "
            f"target {label!r} is not .{expected_kind} data"
        )
    if expected_kind == "long" and expected & 3:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: MOV.L literal is not four-byte aligned"
        )
    if expected_kind == "word" and expected & 1:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: MOV.W literal is not two-byte aligned"
        )
    return True


def validate_source_blob(
    parsed: ParsedSource,
    blob: bytes | bytearray | memoryview,
    start: int,
    valid_instruction_addresses: Iterable[int] | None = None,
    *,
    allow_tail_restore: bool = False,
) -> InstructionAudit:
    """Independently audit control flow and PC-relative machine encodings."""
    blob = bytes(blob)
    _validate_sh7058s_instruction_subset(parsed)
    validate_delay_slots(parsed, allow_tail_restore=allow_tail_restore)
    instruction_addresses = {
        statement.address for statement in parsed.statements if statement.kind == "instruction"
    }
    valid_targets = (
        instruction_addresses
        if valid_instruction_addresses is None
        else set(valid_instruction_addresses)
    )
    delayed = 0
    pc_relative = 0
    direct = 0
    indirect = 0
    for statement in parsed.statements:
        if statement.kind != "instruction":
            continue
        offset = statement.address - start
        if offset < 0 or offset + 2 > len(blob):
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: instruction bytes "
                "are outside the supplied blob"
            )
        word = int.from_bytes(blob[offset : offset + 2], "big")
        mnemonic = _mnemonic(statement)
        if mnemonic in DELAYED_CONTROL_MNEMONICS:
            delayed += 1
            slot_offset = offset + 2
            slot = parsed.statement_by_address.get(statement.address + 2)
            safe_tail_restore = (
                allow_tail_restore
                and statement.text.lower() == "jmp @r0"
                and slot is not None
                and slot.kind == "instruction"
                and slot.text.lower() == "mov.l @r15+,r0"
                and blob[slot_offset : slot_offset + 2] == b"\x60\xf6"
            )
            if slot_offset + 2 > len(blob) or (
                blob[slot_offset : slot_offset + 2] != b"\x00\x09" and not safe_tail_restore
            ):
                raise ValueError(
                    f"{parsed.path}:{statement.line_number}: binary "
                    f"{mnemonic.upper()} delay slot is not NOP"
                )
        if _validate_pc_relative_encoding(parsed, statement, word):
            pc_relative += 1
        if mnemonic in DIRECT_BRANCH_MNEMONICS:
            target = _validate_direct_branch_encoding(parsed, statement, word)
            if target not in valid_targets:
                raise ValueError(
                    f"{parsed.path}:{statement.line_number}: branch target "
                    f"{target:#x} is not a declared instruction"
                )
            direct += 1
        elif mnemonic in INDIRECT_CONTROL_MNEMONICS:
            _validate_indirect_control_encoding(parsed, statement, word)
            indirect += 1
    return InstructionAudit(
        instructions=parsed.instruction_count,
        delayed_transfers=delayed,
        pc_relative_references=pc_relative,
        direct_branches=direct,
        indirect_transfers=indirect,
    )


def validate_instruction_semantics(
    layout: Layout,
    parsed_by_unit: Mapping[str, ParsedSource],
    blobs: Mapping[str, bytes | bytearray | memoryview | str | Path],
) -> InstructionAudit:
    """Audit every tracked instruction against the SHA-locked raw blobs."""
    all_instruction_addresses = {
        statement.address
        for parsed in parsed_by_unit.values()
        for statement in parsed.statements
        if statement.kind == "instruction"
    }
    audits = []
    for unit in layout.assembly_units:
        blob = validate_assembled_blob(unit, blobs[unit.key])
        audits.append(
            validate_source_blob(
                parsed_by_unit[unit.key],
                blob,
                unit.span.start,
                all_instruction_addresses,
            )
        )
    return InstructionAudit(
        instructions=sum(item.instructions for item in audits),
        delayed_transfers=sum(item.delayed_transfers for item in audits),
        pc_relative_references=sum(item.pc_relative_references for item in audits),
        direct_branches=sum(item.direct_branches for item in audits),
        indirect_transfers=sum(item.indirect_transfers for item in audits),
    )


_LAYOUT_UNIT_VALIDATORS = {
    "selector_host": _validate_selector_host,
    "cruise_feedback_engine": _validate_feedback_engine,
    "cruise_free_selector": _validate_cruise_free_selector,
    "cruise_free_feedback": _validate_cruise_free_feedback,
    "cruise_free_menu": _validate_cruise_free_menu,
    "eeprom_persistence": _validate_eeprom_persistence,
    "startup_wrapper": _validate_startup_wrapper,
}
_SIMPLE_UNIT_VALIDATORS = {
    "cruise_feedback_wrapper": _validate_feedback_wrapper,
    "secondary_cvtc_adapter": _validate_secondary_cvtc_adapter,
    "ignition_state_adapter": _validate_ignition_state_adapter,
}
_ADAPTER_HELPER_UNITS = frozenset(
    {
        "adapter_select_helper",
        "lookup_adapters",
        "full_dfco_adapter",
        "idle_ignition_adapter",
    }
)


def _validate_unit_abi(parsed: ParsedSource, unit: AssemblyUnit, layout: Layout) -> None:
    if unit.key in _LAYOUT_UNIT_VALIDATORS:
        _LAYOUT_UNIT_VALIDATORS[unit.key](parsed, layout)
    elif unit.key in _SIMPLE_UNIT_VALIDATORS:
        _SIMPLE_UNIT_VALIDATORS[unit.key](parsed)
    elif unit.key in _ADAPTER_HELPER_UNITS:
        _validate_registers_and_control_flow(
            parsed,
            layout.code_region_by_key["adapter_select_helper"].entry,
            allowed_jump_registers=(
                ("r0", "r3") if unit.key == "idle_ignition_adapter" else ("r3",)
            ),
        )
    elif unit.key == "limiter_commit":
        _validate_limiter_commit(parsed, layout.variant)
    else:
        raise ValueError(f"{unit.key}: no source-level ABI validator is registered")


def _parse_unit_source(
    unit: AssemblyUnit,
    source_dir: Path,
    source_texts: Mapping[str, str],
    rom_symbols: Mapping[str, int],
) -> ParsedSource:
    source_path = source_dir / unit.source
    if unit.key in source_texts:
        return parse_source_text(
            source_texts[unit.key],
            source_path,
            unit.span.start,
            unit.span.end,
            symbols=rom_symbols,
        )
    return parse_source(source_path, unit.span.start, unit.span.end, symbols=rom_symbols)


def validate_assembly_sources(layout: Layout | None = None) -> dict[str, ParsedSource]:
    """Cross-check all implemented source slices with the exact layout."""
    layout = layout or load_layout()
    source_dir = DEFAULT_MANIFEST.parent
    literal_by_unit = layout.source_literal_by_unit
    expected_literals = (
        {key: value for values in literal_by_unit.values() for key, value in values.items()}
        if literal_by_unit
        else _expected_long_literals(layout)
    )
    actual_literals: dict[str, int] = {}
    parsed_by_unit: dict[str, ParsedSource] = {}
    source_texts = layout.source_text_by_unit
    rom_symbols = target_symbols.symbols_for_rom(layout.rom)

    for unit in layout.assembly_units:
        parsed = _parse_unit_source(unit, source_dir, source_texts, rom_symbols)
        parsed_by_unit[unit.key] = parsed
        _validate_sh7058s_instruction_subset(parsed)
        validate_delay_slots(parsed)
        if parsed.instruction_count != unit.instruction_count:
            raise ValueError(
                f"{unit.key}: source has {parsed.instruction_count} "
                f"instructions, expected {unit.instruction_count}"
            )
        if parsed.data_bytes != unit.data_bytes:
            raise ValueError(
                f"{unit.key}: source has {parsed.data_bytes} data bytes, expected {unit.data_bytes}"
            )
        for key in unit.code_regions:
            entry = layout.code_region_by_key[key].entry
            if parsed.labels.get(key) != entry:
                raise ValueError(f"{unit.key}: label {key} does not match entry {entry:#x}")
        _validate_unit_abi(parsed, unit, layout)
        unit_literals = _long_literals(parsed)
        overlap = actual_literals.keys() & unit_literals.keys()
        if overlap:
            raise ValueError("assembly literal labels repeat: " + ", ".join(sorted(overlap)))
        actual_literals.update(unit_literals)

    if actual_literals != expected_literals:
        missing = expected_literals.keys() - actual_literals.keys()
        extra = actual_literals.keys() - expected_literals.keys()
        wrong = {
            key
            for key in expected_literals.keys() & actual_literals.keys()
            if expected_literals[key] != actual_literals[key]
        }
        raise ValueError(
            "assembly literals differ"
            f"; missing={sorted(missing)}"
            f"; extra={sorted(extra)}"
            f"; wrong={sorted(wrong)}"
        )
    return parsed_by_unit


def _blob_argument(text: str) -> tuple[str, Path]:
    key, separator, path = text.partition("=")
    if not separator or not key or not path:
        raise argparse.ArgumentTypeError("expected KEY=PATH")
    return key, Path(path)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--blob",
        action="append",
        type=_blob_argument,
        default=[],
        metavar="KEY=PATH",
        help="validate one Ghidra output blob against its manifest SHA-256",
    )
    args = parser.parse_args(argv)
    layout = load_layout()
    parsed = validate_assembly_sources(layout)
    unit_by_key = layout.assembly_unit_by_key
    seen: set[str] = set()
    blobs: dict[str, bytes] = {}
    all_instruction_addresses = {
        statement.address
        for unit_source in parsed.values()
        for statement in unit_source.statements
        if statement.kind == "instruction"
    }
    for key, path in args.blob:
        if key not in unit_by_key:
            parser.error(f"unknown assembly unit {key!r}")
        if key in seen:
            parser.error(f"duplicate blob for {key!r}")
        blob = validate_assembled_blob(unit_by_key[key], path)
        validate_source_blob(
            parsed[key],
            blob,
            unit_by_key[key].span.start,
            all_instruction_addresses,
        )
        blobs[key] = blob
        seen.add(key)
    audit = (
        validate_instruction_semantics(layout, parsed, blobs) if seen == set(unit_by_key) else None
    )
    print(
        "status=PASS"
        f" sources={len(parsed)}"
        f" instructions={sum(unit.instruction_count for unit in layout.assembly_units)}"
        f" data_bytes={sum(unit.data_bytes for unit in layout.assembly_units)}"
        f" blobs={len(seen)}"
        + (
            f" delayed_transfers={audit.delayed_transfers}"
            f" pc_relative_references={audit.pc_relative_references}"
            f" direct_branches={audit.direct_branches}"
            f" indirect_transfers={audit.indirect_transfers}"
            if audit is not None
            else ""
        )
    )


if __name__ == "__main__":
    main()
