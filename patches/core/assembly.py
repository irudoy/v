"""Shared SH-2E assembly parser and machine-byte control-flow auditor."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from patches.core._assembly_parse import (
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
    _instruction_texts,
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
from patches.core.layout import AssemblyLayoutLike, validate_assembled_blob

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

header_symbols = _header_symbols
strip_comment = _strip_comment
long_literals = _long_literals
word_literals = _word_literals
instruction_texts = _instruction_texts
validate_sh7058s_instruction_subset = _validate_sh7058s_instruction_subset

__all__ = [
    "ALLOWED_REGISTERS",
    "CONTROL_RE",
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
    "SH7058S_SH2E_MNEMONICS",
    "SYMBOL_RE",
    "InstructionAudit",
    "ParsedSource",
    "SourceStatement",
    "expand_c_includes",
    "expand_includes",
    "header_symbols",
    "instruction_texts",
    "long_literals",
    "mnemonic",
    "parse_source",
    "parse_source_text",
    "source_target",
    "strip_comment",
    "validate_delay_slots",
    "validate_direct_branch_encoding",
    "validate_instruction_semantics",
    "validate_sh7058s_instruction_subset",
    "validate_source_blob",
    "word_literals",
]


def mnemonic(statement: SourceStatement) -> str:
    """Return the normalized lowercase SH-2E mnemonic of an instruction statement."""
    return statement.text.split(None, 1)[0].lower()


_mnemonic = mnemonic


def _sign_extend(value: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


def source_target(parsed: ParsedSource, statement: SourceStatement) -> int:
    """Resolve the direct branch/call target address of an instruction statement."""
    operand = statement.text.split(None, 1)[1].strip()
    if operand in parsed.labels:
        return parsed.labels[operand]
    try:
        return _number(operand)
    except ValueError as error:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: unresolved control-flow target {operand!r}"
        ) from error


_source_target = source_target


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


def validate_direct_branch_encoding(
    parsed: ParsedSource,
    statement: SourceStatement,
    word: int,
) -> int:
    """Decode and validate a direct SH-2E branch machine word against its parsed target."""
    branch_mnemonic = _mnemonic(statement)
    if branch_mnemonic in {"bra", "bsr"}:
        expected_prefix = 0xA000 if branch_mnemonic == "bra" else 0xB000
        if word & 0xF000 != expected_prefix:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: {branch_mnemonic.upper()} "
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
        if word & 0xFF00 != prefixes[branch_mnemonic]:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: {branch_mnemonic.upper()} "
                f"machine word is {word:#06x}"
            )
        displacement = _sign_extend(word & 0x00FF, 8)
    actual = statement.address + 4 + displacement * 2
    expected = _source_target(parsed, statement)
    if actual != expected:
        raise ValueError(
            f"{parsed.path}:{statement.line_number}: {branch_mnemonic.upper()} "
            f"targets {actual:#x}, expected {expected:#x}"
        )
    return actual


_validate_direct_branch_encoding = validate_direct_branch_encoding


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
    layout: AssemblyLayoutLike,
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
