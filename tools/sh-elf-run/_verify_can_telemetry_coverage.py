"""PC-trace coverage, instruction binding, and wire round-trip checks for CAN telemetry."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import verify_map_switching as base_verifier

from patches.launch_control import launch_control_layout
from patches.map_switching import map_switching_assembly, map_switching_layout
from tools.protocols import can_telemetry as host_decoder
from tools.protocols import can_telemetry_schema

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches.can_telemetry import can_telemetry_layout

CAN_COVERAGE_UNITS = ("wrappers", "control", "ecu_control", "capture", "completion")
CAPTURE_MEASURED_REGIONS = (
    "capture",
    "watch_slot",
    "build_bank",
    "knock_margin_wrapper",
    "request_frame",
)
COMPLETION_MEASURED_REGIONS = ("sle1_isr", "completion", "control_dispatch")
# Simulator-only staging block of the knock evaluator stub inside the test RAM
# window: destination address, 32-bit value, call count.
EVALUATOR_STAGE_ADDRESS = 0x0100FF00
EVALUATOR_STUB_CODE = bytes.fromhex("d105621253112232501270011102e4ffe5ffe6ff000be7ff")
_SUPPORTED_TRANSFERS = {"bt", "bf", "bra", "bsr", "jsr", "rts", "rte"}


class VerificationError(RuntimeError):
    """Raised when the CAN telemetry executable contract fails."""


@dataclass
class _WrapperModel:
    evaluator: int
    evaluator_return: int
    config_entry: int
    private_returns: set[int]
    entries: set[int]
    request_entry: int
    build_entry: int
    isr_entry: int
    isr_span: map_switching_layout.AddressRange
    startup_span: map_switching_layout.AddressRange | None
    startup_chain: int | None
    completion_entry: int
    capture_callees: set[int]
    tail_chain: bool
    stock_isr: int | None
    instructions: dict[int, int] = field(default_factory=dict)
    outcomes: set[tuple[int, int]] = field(default_factory=set)
    slots: set[int] = field(default_factory=set)
    call_targets: dict[int, int] = field(default_factory=dict)
    direct_targets: dict[int, int] = field(default_factory=dict)
    tail_targets: dict[int, int] = field(default_factory=dict)
    config_calls: set[int] = field(default_factory=set)


@dataclass
class _TraceState:
    seen: set[int] = field(default_factory=set)
    observed_outcomes: set[tuple[int, int]] = field(default_factory=set)
    observed_slots: set[int] = field(default_factory=set)
    returned: set[int] = field(default_factory=set)
    call_returns: set[tuple[int | None, int, int | None]] = field(default_factory=set)
    observed_config_returns: set[tuple[int, int, int, int]] = field(default_factory=set)
    frames: list[tuple[int | None, int, int | None]] = field(default_factory=list)


def knock_evaluator_stub(address: int) -> bytes:
    """Build the simulator-only stand-in of the stock knock slice evaluator.

    The stub stores the staged value at the staged destination, counts the
    call, overwrites r0 through r7, and returns. The harness stages the
    offset-binary metric of the evaluated channel, so a wrapper that reads the
    channel state before the stock call observes the stale metric instead.
    """
    if address % 4:
        raise VerificationError(f"knock evaluator stub is not aligned at {address:#x}")
    return EVALUATOR_STUB_CODE + EVALUATOR_STAGE_ADDRESS.to_bytes(4, "big")


def _bounded_capture_callers(
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
) -> tuple[tuple[int, int | None], ...]:
    """Return call sites into measured capture leaves without qualifying their bodies."""
    found: list[tuple[int, int | None]] = []
    for parsed in parsed_by_unit.values():
        statements = getattr(parsed, "statements", ())
        if not statements:
            continue
        by_address = parsed.statement_by_address
        for row in statements:
            if row.kind != "instruction":
                continue
            pool = None
            if row.text == "jsr @r0":
                previous = by_address.get(row.address - 2)
                if not (
                    previous
                    and previous.kind == "instruction"
                    and previous.text == "mov.l @(telemetry_completion_request_frame,pc),r0"
                ):
                    continue
                pool = parsed.labels["telemetry_completion_request_frame"]
            elif row.text not in {"bsr telemetry_request_frame", "bsr telemetry_build_bank"}:
                continue
            delay = by_address.get(row.address + 2)
            if delay is None or delay.kind != "instruction" or delay.text != "nop":
                raise VerificationError("bounded capture caller lacks its delay nop")
            found.append((row.address, pool))
    return tuple(found)


def _in_measured_region(address: int, layout: can_telemetry_layout.Layout) -> bool:
    for key in ("capture", "completion"):
        regions = _measured_regions(key)
        if regions is None:
            continue
        for name in regions:
            span = layout.code_region_by_key[name].span
            if span.start <= address < span.end:
                return True
    return False


def _measured_regions(key: str) -> tuple[str, ...] | None:
    if key == "capture":
        return CAPTURE_MEASURED_REGIONS
    if key == "completion":
        return COMPLETION_MEASURED_REGIONS
    return None


def _measured_statements(
    key: str,
    parsed: map_switching_assembly.ParsedSource,
    layout: can_telemetry_layout.Layout,
) -> tuple[map_switching_assembly.SourceStatement, ...]:
    """Select fixed regions without qualifying the other entries of a unit."""
    if not parsed.statements:
        return parsed.statements
    regions = _measured_regions(key)
    if regions is None:
        return parsed.statements
    spans = tuple(layout.code_region_by_key[name].span for name in regions)
    return tuple(
        row
        for row in parsed.statements
        if any(span.start <= row.address < span.end for span in spans)
    )


def _check_unit_hcan_mailbox_movl(
    unit_key: str,
    parsed: map_switching_assembly.ParsedSource,
    mb_labels: set[str],
) -> None:
    mb_regs: set[str] = set()
    for row in parsed.statements:
        if row.kind != "instruction":
            continue
        text = row.text.lower()
        m_load = re.match(r"mov\.l @\(([^,]+),pc\),r(\d+)$", text)
        if m_load:
            reg = f"r{m_load.group(2)}"
            if m_load.group(1) in mb_labels:
                mb_regs.add(reg)
            else:
                mb_regs.discard(reg)
            continue
        for reg in list(mb_regs):
            if re.search(rf"\bmov\.l\b.*(?:@{reg}\b|@\(.*,\s*{reg}\))", text):
                raise VerificationError(
                    f"{unit_key} {row.address:#x}: prohibited 32-bit mov.l on "
                    f"16-bit HCAN-II mailbox register ({row.text})"
                )
            if re.match(
                rf"(?:mov(?:\.[bwl])?|sub|and|or|xor|shl|shr|ext)\S*\s+.*,\s*{reg}$", text
            ) or re.match(rf"add\s+r\d+,\s*{reg}$", text):
                mb_regs.discard(reg)
        if text.startswith(("jsr ", "bsr ", "rts", "rte", "jmp ")):
            mb_regs.clear()


def require_no_hcan_mailbox_movl(
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
) -> None:
    """Reject prohibited 32-bit mov.l accesses to 16-bit HCAN-II mailbox registers (#288)."""
    hcan_mb_start, hcan_mb_end = 0xFFFFD900, 0xFFFFDE00
    for unit_key, parsed in parsed_by_unit.items():
        if not any(row.kind == "instruction" for row in parsed.statements):
            continue
        mb_labels = {
            label
            for label, value in map_switching_assembly._long_literals(parsed).items()  # noqa: SLF001
            if hcan_mb_start <= value < hcan_mb_end
        }
        if mb_labels:
            _check_unit_hcan_mailbox_movl(unit_key, parsed, mb_labels)


def _require_jsr_literal_unchanged(
    row: map_switching_assembly.SourceStatement,
    parsed: map_switching_assembly.ParsedSource,
    fixture: bytes | bytearray,
    composed: bytes | bytearray,
) -> None:
    previous = parsed.statement_by_address.get(row.address - 2)
    literal = (
        map_switching_assembly.PC_RELATIVE_RE.fullmatch(previous.text)
        if previous and previous.kind == "instruction"
        else None
    )
    if (
        row.text != "jsr @r0"
        or literal is None
        or literal.group("width") != "l"
        or literal.group("register") != "r0"
    ):
        raise VerificationError(f"unbound CAN wrapper call at {row.address:#010x}")
    pool = parsed.labels[literal.group("label")]
    operand = parsed.statement_by_address.get(pool)
    if operand is None or operand.kind != "long" or operand.size != 4:
        raise VerificationError(f"CAN wrapper call pool is not one typed long at {pool:#010x}")
    if fixture[pool : pool + 4] != composed[pool : pool + 4]:
        raise VerificationError(f"simulator changes CAN wrapper control literal at {pool:#010x}")


def require_wrapper_instruction_bytes(
    fixture: bytes | bytearray,
    composed: bytes | bytearray,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
    layout: can_telemetry_layout.Layout,
) -> None:
    """Bind wrapper instruction words and ROM call operands after all stubs."""
    for key in CAN_COVERAGE_UNITS:
        parsed = parsed_by_unit[key]
        for row in _measured_statements(key, parsed, layout):
            if row.kind != "instruction":
                continue
            if fixture[row.address : row.address + 2] != composed[row.address : row.address + 2]:
                raise VerificationError(
                    f"simulator changes CAN wrapper instruction at {row.address:#010x}"
                )
            if map_switching_assembly._mnemonic(row) == "jsr":  # noqa: SLF001
                _require_jsr_literal_unchanged(row, parsed, fixture, composed)
    for address, pool in _bounded_capture_callers(parsed_by_unit):
        if fixture[address : address + 4] != composed[address : address + 4]:
            raise VerificationError("simulator changes bounded capture caller")
        if pool is not None and fixture[pool : pool + 4] != composed[pool : pool + 4]:
            raise VerificationError("simulator changes bounded capture caller")


def _record_jmp_target(
    model: _WrapperModel,
    parsed: map_switching_assembly.ParsedSource,
    row: map_switching_assembly.SourceStatement,
    fixture: bytes | bytearray,
) -> None:
    pc = row.address
    in_isr = model.tail_chain and model.isr_span.start <= pc < model.isr_span.end
    in_startup = (
        model.startup_span is not None
        and model.startup_chain is not None
        and model.startup_span.start <= pc < model.startup_span.end
    )
    if not ((in_isr or in_startup) and row.text == "jmp @r0"):
        raise VerificationError(f"unsupported CAN wrapper transfer at {pc:#010x}")
    previous = parsed.statement_by_address.get(pc - 2)
    literal = map_switching_assembly.PC_RELATIVE_RE.fullmatch(previous.text) if previous else None
    if literal is None or literal.group("width") != "l" or literal.group("register") != "r0":
        raise VerificationError(f"unbound CAN wrapper call at {pc:#010x}")
    pool = parsed.labels[literal.group("label")]
    expected_target = model.stock_isr if in_isr else model.startup_chain
    if (
        expected_target is None
        or int.from_bytes(fixture[pool : pool + 4], "big") != expected_target
    ):
        target_display = expected_target if expected_target is not None else 0
        raise VerificationError(f"CAN tail does not target {target_display:#010x} at {pc:#010x}")
    model.tail_targets[pc] = expected_target
    model.slots.add(pc + 2)


def _record_direct_branch(
    model: _WrapperModel,
    parsed: map_switching_assembly.ParsedSource,
    row: map_switching_assembly.SourceStatement,
    mnemonic: str,
    layout: can_telemetry_layout.Layout,
) -> None:
    pc = row.address
    target = map_switching_assembly._validate_direct_branch_encoding(  # noqa: SLF001
        parsed, row, model.instructions[pc]
    )
    if mnemonic in {"bt", "bf"}:
        model.outcomes.update(((pc, target), (pc, pc + 2)))
    elif mnemonic == "bra":
        model.direct_targets[pc] = target
    elif target == model.config_entry:
        model.call_targets[pc] = target
        model.config_calls.add(pc)
    elif (
        target in model.capture_callees
        or _in_measured_region(target, layout)
        or target in parsed.labels.values()
    ):
        model.call_targets[pc] = target
    else:
        raise VerificationError(f"unsupported CAN BSR target at {pc:#010x}")


def _record_jsr_target(
    model: _WrapperModel,
    parsed: map_switching_assembly.ParsedSource,
    row: map_switching_assembly.SourceStatement,
    fixture: bytes | bytearray,
) -> None:
    pc = row.address
    previous = parsed.statement_by_address.get(pc - 2)
    literal = map_switching_assembly.PC_RELATIVE_RE.fullmatch(previous.text) if previous else None
    if (
        row.text != "jsr @r0"
        or literal is None
        or literal.group("width") != "l"
        or literal.group("register") != "r0"
    ):
        raise VerificationError(f"unbound CAN wrapper call at {pc:#010x}")
    pool = parsed.labels[literal.group("label")]
    target = int.from_bytes(fixture[pool : pool + 4], "big")
    model.call_targets[pc] = target
    if target == model.config_entry:
        model.config_calls.add(pc)


def _record_measured_instruction(
    model: _WrapperModel,
    parsed: map_switching_assembly.ParsedSource,
    row: map_switching_assembly.SourceStatement,
    fixture: bytes | bytearray,
    layout: can_telemetry_layout.Layout,
) -> None:
    pc = row.address
    model.instructions[pc] = int.from_bytes(fixture[pc : pc + 2], "big")
    mnemonic = map_switching_assembly._mnemonic(row)  # noqa: SLF001
    if mnemonic == "jmp":
        _record_jmp_target(model, parsed, row, fixture)
        return
    if mnemonic == "rte" and not (model.isr_span.start <= pc < model.isr_span.end):
        raise VerificationError(f"unsupported CAN wrapper transfer at {pc:#010x}")
    unsupported = (
        map_switching_assembly.DIRECT_BRANCH_MNEMONICS
        | map_switching_assembly.INDIRECT_CONTROL_MNEMONICS
    ) - _SUPPORTED_TRANSFERS
    if mnemonic in unsupported:
        raise VerificationError(f"unsupported CAN wrapper transfer at {pc:#010x}")
    if mnemonic in {"bt", "bf", "bra", "bsr"}:
        _record_direct_branch(model, parsed, row, mnemonic, layout)
    if mnemonic in {"jsr", "rts", "bra", "bsr", "rte"}:
        model.slots.add(pc + 2)
    if mnemonic == "jsr":
        _record_jsr_target(model, parsed, row, fixture)


def _build_wrapper_model(
    fixture: bytes | bytearray,
    layout: can_telemetry_layout.Layout,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
) -> _WrapperModel:
    evaluator = layout.hook_by_key["knock_margin_latch"].stock
    stub = knock_evaluator_stub(evaluator)
    if fixture[evaluator : evaluator + len(stub)] != stub:
        raise VerificationError("CAN knock evaluator stand-in differs")
    capture_parsed = parsed_by_unit["capture"]
    config_entry = capture_parsed.labels["telemetry_config_valid"]
    config_end = layout.code_region_by_key["capture"].span.end
    private_returns = {
        row.address
        for row in capture_parsed.statements
        if row.kind == "instruction"
        and config_entry <= row.address < config_end
        and map_switching_assembly._mnemonic(row) == "rts"  # noqa: SLF001
    }
    request_entry = layout.code_region_by_key["request_frame"].entry
    build_entry = layout.code_region_by_key["build_bank"].entry
    startup_region = layout.code_region_by_key.get("startup_wrapper")
    startup_hook = layout.hook_by_key.get("startup_state_clear")
    tail_chain = getattr(layout, "variant", "") == "mailbox26-tail-chain"
    model = _WrapperModel(
        evaluator=evaluator,
        evaluator_return=evaluator + len(EVALUATOR_STUB_CODE) - 4,
        config_entry=config_entry,
        private_returns=private_returns,
        entries={config_entry},
        request_entry=request_entry,
        build_entry=build_entry,
        isr_entry=layout.code_region_by_key["sle1_isr"].entry,
        isr_span=layout.code_region_by_key["sle1_isr"].span,
        startup_span=getattr(startup_region, "span", None),
        startup_chain=startup_hook.stock if startup_hook is not None else None,
        completion_entry=layout.code_region_by_key["completion"].entry,
        capture_callees={request_entry, build_entry},
        tail_chain=tail_chain,
        stock_isr=layout.hook_by_key["hcan1_sle1_vector"].stock if tail_chain else None,
    )
    if (
        model.startup_chain is not None
        and model.startup_chain
        == launch_control_layout.load_layout().code_region_by_key["startup_wrapper"].entry
    ):
        lc_span = launch_control_layout.load_layout().code_region_by_key["startup_wrapper"].span
        ms_startup = map_switching_layout.load_layout().code_region_by_key["startup_wrapper"].entry
        for pc in range(lc_span.start, lc_span.end, 2):
            if pc + 2 <= len(fixture) and int.from_bytes(fixture[pc : pc + 2], "big") == 0x402B:
                model.tail_targets[pc] = ms_startup
    for key in CAN_COVERAGE_UNITS:
        parsed = parsed_by_unit[key]
        regions = _measured_regions(key) or layout.assembly_unit_by_key[key].code_regions
        model.entries.update(layout.code_region_by_key[name].entry for name in regions)
        for row in _measured_statements(key, parsed, layout):
            if row.kind == "instruction":
                _record_measured_instruction(model, parsed, row, fixture, layout)
    if (
        not model.entries <= model.instructions.keys()
        or not private_returns
        or not model.config_calls
    ):
        raise VerificationError("CAN entries/private returns lack typed instructions")
    return model


def _handle_call_record(
    records: Sequence[tuple[int, int, int]],
    index: int,
    model: _WrapperModel,
    state: _TraceState,
    allowed_origins: tuple[Mapping[int, int], set[int]],
) -> None:
    invoke_words, bounded_callers = allowed_origins
    pc = records[index][0]
    target = base_verifier._trace_successor(records, index, delayed=True)  # noqa: SLF001
    if pc in model.call_targets and target != model.call_targets[pc]:
        raise VerificationError(f"executed CAN callee differs at {pc:#010x}")
    if target == model.config_entry and pc not in model.config_calls:
        raise VerificationError(f"unbound CAN config caller at {pc:#010x}")
    if (
        not state.frames
        and target in model.entries
        and pc not in invoke_words
        and pc not in bounded_callers
    ):
        raise VerificationError(f"CAN wrapper origin is outside bound invoke code at {pc:#010x}")
    if state.frames or target in model.entries or pc in model.call_targets:
        state.frames.append((pc, target, pc + 4))


def _handle_rts_record(
    records: Sequence[tuple[int, int, int]],
    index: int,
    model: _WrapperModel,
    state: _TraceState,
) -> None:
    pc = records[index][0]
    target = base_verifier._trace_successor(records, index, delayed=True)  # noqa: SLF001
    if (
        pc not in model.instructions
        and len(state.frames) == 1
        and state.frames[0][1] == model.isr_entry
        and state.frames[0][2] is None
    ):
        return
    if not state.frames:
        raise VerificationError(f"CAN wrapper return lacks its invoke frame at {pc:#010x}")
    call, entry, continuation = state.frames.pop()
    if continuation is None or target != continuation:
        raise VerificationError(f"executed CAN return differs at {pc:#010x}")
    if entry == model.evaluator and pc != model.evaluator_return:
        raise VerificationError(f"unsupported CAN evaluator return path at {pc:#010x}")
    if entry == model.config_entry:
        if call not in model.config_calls or pc not in model.private_returns:
            raise VerificationError(f"unsupported CAN config return path at {pc:#010x}")
        state.observed_config_returns.add((call, entry, pc, continuation))
    if entry in model.entries:
        state.returned.add(entry)
    if entry in model.entries or call in model.call_targets:
        state.call_returns.add((call, entry, continuation))


def _handle_rte_record(
    records: Sequence[tuple[int, int, int]],
    index: int,
    model: _WrapperModel,
    state: _TraceState,
) -> None:
    pc = records[index][0]
    following = index + 1
    if following >= len(records) or records[following][0::2] != (pc + 2, 1):
        raise VerificationError(f"missing executed delay slot at {pc + 2:#010x}")
    if pc in model.instructions:
        if not state.frames:
            raise VerificationError(f"CAN exception return lacks its frame at {pc:#010x}")
        call, entry, continuation = state.frames.pop()
        if entry != model.isr_entry or continuation is not None or call is not None:
            raise VerificationError(f"CAN exception return leaves frame {entry:#010x}")
        state.returned.add(entry)
        return
    if model.tail_chain and pc == model.stock_isr:
        if state.frames != [(None, model.isr_entry, None)]:
            raise VerificationError(f"CAN exception return leaves frame at {pc:#010x}")
        state.frames.pop()
        state.returned.add(model.isr_entry)
        return
    if state.frames:
        raise VerificationError(f"unsupported transfer in active CAN wrapper frame at {pc:#010x}")


def _check_branch_and_slot_targets(
    records: Sequence[tuple[int, int, int]],
    index: int,
    model: _WrapperModel,
    state: _TraceState,
) -> None:
    pc, word, _delay = records[index]
    if pc in model.instructions and word & 0xFF00 in {0x8900, 0x8B00}:
        successor = base_verifier._trace_successor(records, index, delayed=False)  # noqa: SLF001
        if (pc, successor) not in model.outcomes:
            raise VerificationError(f"executed CAN conditional successor differs at {pc:#010x}")
        state.observed_outcomes.add((pc, successor))
    if pc + 2 in model.slots and word != 0x002B:
        base_verifier._trace_successor(records, index, delayed=True)  # noqa: SLF001
    if (
        pc in model.direct_targets
        and base_verifier._trace_successor(records, index, delayed=True) != model.direct_targets[pc]  # noqa: SLF001
    ):
        raise VerificationError(f"executed CAN BRA successor differs at {pc:#010x}")
    if (
        pc in model.tail_targets
        and base_verifier._trace_successor(records, index, delayed=True) != model.tail_targets[pc]  # noqa: SLF001
    ):
        raise VerificationError(f"executed CAN SLE1 tail differs at {pc:#010x}")


def _check_non_delay_control(
    records: Sequence[tuple[int, int, int]],
    index: int,
    model: _WrapperModel,
    state: _TraceState,
    allowed_origins: tuple[Mapping[int, int], set[int]],
) -> None:
    pc, word, _delay = records[index]
    if pc == model.isr_entry and not state.frames:
        state.frames.append((None, model.isr_entry, None))
    if pc in model.instructions and not state.frames:
        raise VerificationError(f"CAN wrapper instruction lacks its invoke frame at {pc:#010x}")
    _check_branch_and_slot_targets(records, index, model, state)
    if word & 0xF0FF == 0x400B or word & 0xF000 == 0xB000:
        _handle_call_record(records, index, model, state, allowed_origins)
    elif word == 0x002B:
        _handle_rte_record(records, index, model, state)
    elif word == 0x000B and (state.frames or pc in model.instructions):
        _handle_rts_record(records, index, model, state)
    elif (
        state.frames
        and pc not in model.tail_targets
        and (word & 0xFF00 == 0xC300 or word & 0xF0FF in {0x0003, 0x0023, 0x402B})
    ):
        raise VerificationError(f"unsupported transfer in active CAN wrapper frame at {pc:#010x}")


def _assert_wrapper_coverage_complete(
    model: _WrapperModel,
    state: _TraceState,
    invoke_words: Mapping[int, int],
) -> dict[str, int]:
    expected_config_returns = {
        (call, model.config_entry, returned, call + 4)
        for call in model.config_calls
        for returned in model.private_returns
    }
    for missing in sorted(model.entries - state.seen):
        raise VerificationError(f"uncovered CAN wrapper entry {missing:#010x}")
    for pc, target in sorted(model.outcomes - state.observed_outcomes):
        raise VerificationError(f"uncovered CAN wrapper outcome {pc:#010x}->{target:#010x}")
    for missing in sorted(model.instructions.keys() - state.seen):
        raise VerificationError(f"uncovered CAN wrapper instruction {missing:#010x}")
    for call, _entry, returned_pc, continuation in sorted(
        expected_config_returns - state.observed_config_returns
    ):
        raise VerificationError(
            f"uncovered CAN config return {call:#010x}->{returned_pc:#010x}->{continuation:#010x}"
        )
    if (
        state.frames
        or model.entries - state.returned
        or model.call_targets.keys() - {row[0] for row in state.call_returns}
    ):
        raise VerificationError("uncovered CAN wrapper call/return path")
    for missing in sorted(model.slots - state.observed_slots):
        raise VerificationError(f"uncovered CAN wrapper delay slot {missing:#010x}")
    for name, entry in (("request", model.request_entry), ("completion", model.completion_entry)):
        if not any(
            call in invoke_words and returned_entry == entry
            for call, returned_entry, _continuation in state.call_returns
        ):
            raise VerificationError(f"uncovered CAN {name} invoke return {entry:#010x}")
    return {
        "entries": len(model.entries & state.seen),
        "instructions": len(model.instructions.keys() & state.seen),
        "outcomes": len(model.outcomes & state.observed_outcomes),
        "delay_slots": len(model.slots & state.observed_slots),
        "call_return_paths": len(state.call_returns),
        "config_return_paths": len(state.observed_config_returns & expected_config_returns),
    }


def require_wrapper_coverage(
    records: Sequence[tuple[int, int, int]],
    fixture: bytes | bytearray,
    layout: can_telemetry_layout.Layout,
    parsed_by_unit: Mapping[str, map_switching_assembly.ParsedSource],
    invoke_words: Mapping[int, int],
) -> dict[str, int]:
    """Measure only canonical CAN wrapper entries, loops and call/return paths."""
    model = _build_wrapper_model(fixture, layout, parsed_by_unit)
    bounded_callers = {address for address, _pool in _bounded_capture_callers(parsed_by_unit)}
    state = _TraceState()
    allowed_origins = (invoke_words, bounded_callers)
    for index, (pc, word, delay) in enumerate(records):
        if 0 <= pc < len(fixture) - 1:
            expected = int.from_bytes(fixture[pc : pc + 2], "big")
        elif pc in invoke_words:
            expected = invoke_words[pc]
        else:
            raise VerificationError(f"executed CAN PC outside bound ROM/invoke code at {pc:#010x}")
        if word != expected:
            raise VerificationError(f"executed CAN opcode differs at {pc:#010x}")
        state.seen.add(pc)
        if delay:
            if not index or records[index - 1][0] != pc - 2 or records[index - 1][2]:
                raise VerificationError(f"orphan CAN delay slot at {pc:#010x}")
            state.observed_slots.add(pc)
            continue
        _check_non_delay_control(records, index, model, state, allowed_origins)
    return _assert_wrapper_coverage_complete(model, state, invoke_words)


def _verify_emitted_wire_roundtrip(stdout: str) -> None:
    """Decode the 8-tick Multi-ID + Dynamic Watch stream emitted by SH-2E."""
    wire_frames = re.findall(
        r"^WIRE_FRAME id=0x([0-9a-fA-F]{3}) data=([0-9a-fA-F]{16})$",
        stdout,
        re.MULTILINE,
    )
    if not wire_frames:
        raise VerificationError("CAN harness emitted no WIRE_FRAME records")
    specs = (
        can_telemetry_schema.WatchSlotSpec("w_u32", 0xFFFF3000, 4, signed=False),
        can_telemetry_schema.WatchSlotSpec("w_u16", 0xFFFF3004, 2, signed=False),
        can_telemetry_schema.WatchSlotSpec("w_u8", 0xFFFF3006, 1, signed=False),
        can_telemetry_schema.WatchSlotSpec("w_g1", 0xFFFF3008, 2, signed=False),
    )
    session = host_decoder.WatchSession(
        generation=5,
        divider=2,
        groups=((specs[0], specs[1], specs[2]), (specs[3],)),
    )
    decoder = host_decoder.Decoder(watch_session=session)
    ticks = []
    for index, (id_hex, data_hex) in enumerate(wire_frames):
        can_id = int(id_hex, 16)
        payload = bytes.fromhex(data_hex)
        tick = decoder.feed(can_id, payload, timestamp=index * 0.001)
        if tick is not None:
            ticks.append(tick)
    if len(ticks) != 8:
        raise VerificationError(
            f"CAN harness wire round-trip decoded {len(ticks)} ticks, expected 8"
        )
    if decoder.incomplete_groups != 0 or decoder.malformed_frames != 0:
        raise VerificationError(
            f"CAN harness wire round-trip incomplete={decoder.incomplete_groups} "
            f"malformed={decoder.malformed_frames}"
        )
    health_ticks = [t for t in ticks if "protocol_version" in t.fields]
    if len(health_ticks) != 1:
        raise VerificationError("CAN harness wire stream lacks 0x6F8 health tick")
    health = health_ticks[0]
    if (
        health.fields["protocol_version"] != 3
        or health.fields["schema_crc16"] != decoder.schema["_crc16"]
        or health.fields["watch_state"] != 0x45
    ):
        raise VerificationError(f"CAN harness 0x6F8 health mismatch: {health.fields}")
    watch_seen: dict[str, int] = {}
    for tick in ticks:
        watch_seen.update(tick.watch_fields)
    expected_watch = {
        "w_u32": 0x11223344,
        "w_u16": 0x5566,
        "w_u8": 0x77,
        "w_g1": 0xAABB,
    }
    if watch_seen != expected_watch:
        raise VerificationError(
            f"CAN harness Dynamic Watch round-trip mismatch: "
            f"actual={watch_seen} expected={expected_watch}"
        )
