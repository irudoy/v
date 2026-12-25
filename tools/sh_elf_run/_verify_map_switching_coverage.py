"""PC-trace parsing, fixture binding, and payload coverage checks for map switching."""

from __future__ import annotations

import io
import os
import re
import sys
import types
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, cast

from patches.core import assembly as core_assembly
from tools.sh_elf_run._verify_map_switching_consumers import (
    RETURN_STUB,
    STARTUP_TRAMPOLINE,
    THROTTLE_CLUSTER_BOUNDARY,
    THROTTLE_CLUSTER_WINDOWS,
    VerificationError,
)
from tools.sh_elf_run.execution_report import stage

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches import map_switching

TraceRecord = tuple[int, int, int]
_Frame = tuple[int, int, int, set[int], int | None]

PC_COVERAGE_UNITS = (
    "startup_wrapper",
    "limiter_commit",
    "selector_host",
    "cruise_feedback_wrapper",
    "cruise_feedback_engine",
    "cruise_free_selector",
    "cruise_free_feedback",
    "cruise_free_menu",
    "eeprom_persistence",
)
PC_INVOKE_SYMBOLS = {
    "_invoke_r0",
    "_invoke_r4",
    "_invoke_r4_r0",
    "_invoke_r4_r5",
    "_invoke_throttle_scalar",
    "_invoke_with_saved_pr",
}
ADAPTER_COVERAGE_UNITS = (
    "adapter_select_helper",
    "lookup_adapters",
    "full_dfco_adapter",
    "idle_ignition_adapter",
)


@dataclass(frozen=True)
class PayloadCoverageOptions:
    composed_image: bytes | bytearray
    throttle_cluster: bool = False
    adapter_layout: map_switching.Layout | None = None
    pc_coverage_units: Sequence[str] | None = None


@dataclass
class _PayloadExpectations:
    instructions: dict[int, int] = field(default_factory=dict)
    entries: set[int] = field(default_factory=set)
    outcomes: set[tuple[int, int]] = field(default_factory=set)
    slots: set[int] = field(default_factory=set)
    call_targets: dict[int, int] = field(default_factory=dict)
    direct_targets: dict[int, int] = field(default_factory=dict)
    jump_targets: dict[int, int | None] = field(default_factory=dict)
    adapter_owners: dict[int, int] = field(default_factory=dict)
    stock_targets: dict[int, int] = field(default_factory=dict)
    fixture_boundary_pcs: set[int] = field(default_factory=set)
    helper_entry: int | None = None


@dataclass
class _TraceState:
    seen: set[int] = field(default_factory=set)
    observed_outcomes: set[tuple[int, int]] = field(default_factory=set)
    observed_slots: set[int] = field(default_factory=set)
    returned: set[int] = field(default_factory=set)
    call_returns: set[tuple[int, int, int]] = field(default_factory=set)
    frames: list[_Frame] = field(default_factory=list)


def map_coverage_units(
    layout: map_switching.Layout | None,
    pc_coverage_units: Sequence[str] | None = None,
) -> tuple[str, ...]:
    units = PC_COVERAGE_UNITS if pc_coverage_units is None else tuple(pc_coverage_units)
    return tuple(layout.assembly_unit_by_key) if layout is not None else units


_map_coverage_units = map_coverage_units


def adapter_coverage_units(layout: map_switching.Layout | None) -> tuple[str, ...]:
    return ADAPTER_COVERAGE_UNITS + tuple(
        key
        for key in ("secondary_cvtc_adapter", "ignition_state_adapter")
        if layout is not None and key in layout.assembly_unit_by_key
    )


_adapter_coverage_units = adapter_coverage_units


def read_pc_trace(path: Path | str) -> list[TraceRecord]:
    """Require the observer's ordered, complete host-side instruction stream."""
    try:
        lines = Path(path).read_text(encoding="ascii").splitlines()
    except OSError as error:
        raise VerificationError("GNU PC observer did not produce its trace") from error
    if not lines or lines[0] != "VQ_SH_PC_TRACE version=1":
        raise VerificationError("GNU PC trace lacks its version header")
    terminal = re.fullmatch(r"VQ_SH_PC_TRACE end=complete records=([0-9]+)", lines[-1])
    if terminal is None:
        raise VerificationError("GNU PC trace lacks its complete terminal")
    records: list[TraceRecord] = []
    for line in lines[1:-1]:
        match = re.fullmatch(r"pc=([0-9a-f]{8}) opcode=([0-9a-f]{4}) delay=([01])", line)
        if match is None:
            raise VerificationError("malformed GNU PC trace record")
        pc, word, delay = (int(value, 16) for value in match.groups())
        if pc & 1:
            raise VerificationError(f"unaligned executed PC {pc:#010x}")
        records.append((pc, word, delay))
    if not records or len(records) != int(terminal.group(1)):
        raise VerificationError("GNU PC trace record count differs from its terminal")
    return records


def _trace_successor(
    records: Sequence[TraceRecord],
    index: int,
    delayed: bool,  # noqa: FBT001
) -> int:
    pc = records[index][0]
    following = index + 1
    if delayed:
        if following >= len(records) or records[following][0::2] != (pc + 2, 1):
            raise VerificationError(f"missing executed delay slot at {pc + 2:#010x}")
        following += 1
    if following >= len(records) or records[following][2]:
        raise VerificationError(f"missing executed successor of {pc:#010x}")
    return records[following][0]


def _require_control_pool(
    fixture: bytes | bytearray,
    composed_image: bytes | bytearray,
    parsed: core_assembly.ParsedSource,
    statement: core_assembly.SourceStatement | None,
    register: str,
) -> None:
    literal = core_assembly.PC_RELATIVE_RE.fullmatch(statement.text) if statement else None
    if literal is None or literal.group("width") != "l" or literal.group("register") != register:
        raise VerificationError("unbound map ROM control operand")
    pool = parsed.labels[literal.group("label")]
    expected = composed_image[pool : pool + 4]
    if len(expected) != 4 or fixture[pool : pool + 4] != expected:
        raise VerificationError(f"map ROM control pool differs at {pool:#010x}")


def _require_adapter_entry_bindings(
    fixture: bytes | bytearray,
    composed_image: bytes | bytearray,
    parsed: core_assembly.ParsedSource,
    layout: map_switching.Layout,
    key: str,
) -> None:
    unit = layout.assembly_unit_by_key[key]
    for region_key in unit.code_regions:
        if region_key == "adapter_select_helper":
            continue
        region = layout.code_region_by_key[region_key]
        first = parsed.statement_by_address.get(region.entry)
        literal = core_assembly.PC_RELATIVE_RE.fullmatch(first.text) if first else None
        if literal is None or literal.group("width") != "l" or literal.group("register") != "r3":
            raise VerificationError(f"adapter lacks its entry R3 binding at {region.entry:#010x}")
        _require_control_pool(fixture, composed_image, parsed, first, "r3")


def require_map_fixture_bindings(
    fixture: bytes | bytearray,
    composed_image: bytes | bytearray,
    parsed_by_unit: Mapping[str, core_assembly.ParsedSource],
    layout: map_switching.Layout | None,
    *,
    pc_coverage_units: Sequence[str] | None = None,
) -> None:
    """Bind map instructions and ROM control operands before any execution."""
    if len(fixture) != len(composed_image):
        raise VerificationError("map fixture and composed image extents differ")
    adapter_units = adapter_coverage_units(layout)
    for key in map_coverage_units(layout, pc_coverage_units=pc_coverage_units):
        if key not in parsed_by_unit:
            raise VerificationError(f"missing typed map unit: {key}")
        parsed = parsed_by_unit[key]
        for row in parsed.statements:
            if row.kind != "instruction":
                continue
            pc = row.address
            if fixture[pc : pc + 2] != composed_image[pc : pc + 2]:
                raise VerificationError(f"simulator changes payload instruction at {pc:#010x}")
            mnemonic = core_assembly.mnemonic(row)
            if mnemonic in {"jsr", "jmp"} and row.text in {"jsr @r0", "jmp @r0"}:
                _require_control_pool(
                    fixture, composed_image, parsed, parsed.statement_by_address.get(pc - 2), "r0"
                )
        if layout is not None and key in adapter_units:
            _require_adapter_entry_bindings(fixture, composed_image, parsed, layout, key)


@dataclass(frozen=True)
class _CoverageImages:
    fixture: bytes | bytearray
    composed: bytes | bytearray


def _collect_adapter_region_expectations(
    expectations: _PayloadExpectations,
    images: _CoverageImages,
    parsed: core_assembly.ParsedSource,
    regions: Sequence[map_switching.CodeRegion],
    rows: Sequence[core_assembly.SourceStatement],
) -> None:
    for region in regions:
        owned = [row for row in rows if region.span.start <= row.address < region.span.end]
        expectations.adapter_owners.update((row.address, region.entry) for row in owned)
        if region.entry == expectations.helper_entry:
            checked = owned
        else:
            first = owned[0]
            literal = core_assembly.PC_RELATIVE_RE.fullmatch(first.text)
            if (
                first.address != region.entry
                or literal is None
                or literal.group("width") != "l"
                or literal.group("register") != "r3"
            ):
                raise VerificationError(
                    f"adapter lacks its entry R3 binding at {region.entry:#010x}"
                )
            pool = parsed.labels[literal.group("label")]
            stock_target = int.from_bytes(images.composed[pool : pool + 4], "big")
            expectations.stock_targets[region.entry] = stock_target
            if images.fixture[stock_target : stock_target + 4] != RETURN_STUB:
                raise VerificationError("adapter stock boundary is not the declared RTS/NOP stub")
            checked = owned[1:]
        for row in checked:
            if "r3" in core_assembly.REGISTER_RE.findall(row.text) and row.text != "jmp @r3":
                raise VerificationError(f"unsupported adapter R3 use at {row.address:#010x}")


def _collect_adapter_jump_expectation(
    expectations: _PayloadExpectations,
    composed_image: bytes | bytearray,
    parsed: core_assembly.ParsedSource,
    row: core_assembly.SourceStatement,
    mnemonic: str,
) -> None:
    pc = row.address
    if mnemonic in {"jsr", "bsr", "bsrf", "braf", "rts", "rte"}:
        raise VerificationError(f"unsupported adapter transfer at {pc:#010x}")
    if mnemonic != "jmp":
        return
    if row.text == "jmp @r3":
        expectations.jump_targets[pc] = None
        return
    if row.text != "jmp @r0":
        raise VerificationError(f"unsupported adapter JMP at {pc:#010x}")
    previous = parsed.statement_by_address.get(pc - 2)
    literal = core_assembly.PC_RELATIVE_RE.fullmatch(previous.text) if previous else None
    if literal is None or literal.group("width") != "l" or literal.group("register") != "r0":
        raise VerificationError(f"unbound adapter tail target at {pc:#010x}")
    pool = parsed.labels[literal.group("label")]
    target = int.from_bytes(composed_image[pool : pool + 4], "big")
    if target != expectations.helper_entry:
        raise VerificationError(f"adapter tail does not target its helper at {pc:#010x}")
    expectations.jump_targets[pc] = target


def _collect_instruction_expectations(
    expectations: _PayloadExpectations,
    images: _CoverageImages,
    parsed: core_assembly.ParsedSource,
    row: core_assembly.SourceStatement,
    *,
    is_adapter: bool,
) -> None:
    pc = row.address
    word = int.from_bytes(images.fixture[pc : pc + 2], "big")
    expectations.instructions[pc] = word
    mnemonic = core_assembly.mnemonic(row)
    if mnemonic in core_assembly.DELAYED_CONTROL_MNEMONICS:
        expectations.slots.add(pc + 2)
    if mnemonic == "bra":
        expectations.direct_targets[pc] = core_assembly.validate_direct_branch_encoding(
            parsed, row, word
        )
    if is_adapter:
        _collect_adapter_jump_expectation(expectations, images.composed, parsed, row, mnemonic)
    if mnemonic in {"bt", "bf", "bt/s", "bf/s"}:
        target = core_assembly.validate_direct_branch_encoding(parsed, row, word)
        expectations.outcomes.update(
            ((pc, target), (pc, pc + (4 if mnemonic.endswith("/s") else 2)))
        )
    if mnemonic == "bsr":
        expectations.call_targets[pc] = core_assembly.validate_direct_branch_encoding(
            parsed, row, word
        )
    elif mnemonic == "jsr":
        previous = parsed.statement_by_address.get(pc - 2)
        literal = core_assembly.PC_RELATIVE_RE.fullmatch(previous.text) if previous else None
        if (
            literal is None
            or literal.group("width") != "l"
            or literal.group("register") != "r0"
            or row.text != "jsr @r0"
        ):
            raise VerificationError(f"unbound call target in bounded payload at {pc:#010x}")
        pool = parsed.labels[literal.group("label")]
        expectations.call_targets[pc] = int.from_bytes(images.composed[pool : pool + 4], "big")


def _collect_payload_expectations(
    fixture: bytes | bytearray,
    parsed_by_unit: Mapping[str, core_assembly.ParsedSource],
    options: PayloadCoverageOptions,
) -> _PayloadExpectations:
    expectations = _PayloadExpectations()
    images = _CoverageImages(fixture=fixture, composed=options.composed_image)
    layout = options.adapter_layout
    units = map_coverage_units(layout, pc_coverage_units=options.pc_coverage_units)
    adapter_units = adapter_coverage_units(layout)
    if layout is not None:
        expectations.helper_entry = layout.code_region_by_key["adapter_select_helper"].entry
    for key in units:
        parsed = parsed_by_unit[key]
        rows = [row for row in parsed.statements if row.kind == "instruction"]
        is_adapter = layout is not None and key in adapter_units
        if layout is None:
            expectations.entries.add(min(row.address for row in rows))
        else:
            unit = layout.assembly_unit_by_key[key]
            regions = [layout.code_region_by_key[name] for name in unit.code_regions]
            expectations.entries.update(region.entry for region in regions)
            if is_adapter:
                _collect_adapter_region_expectations(expectations, images, parsed, regions, rows)
        for row in rows:
            _collect_instruction_expectations(
                expectations,
                images,
                parsed,
                row,
                is_adapter=is_adapter,
            )
    if options.throttle_cluster:
        expectations.entries.add(0x7584E)
        for start, end in (*THROTTLE_CLUSTER_WINDOWS, (0x7587A, 0x7587E)):
            for pc in range(start, end, 2):
                expectations.instructions[pc] = int.from_bytes(fixture[pc : pc + 2], "big")
                if start == THROTTLE_CLUSTER_BOUNDARY:
                    expectations.fixture_boundary_pcs.add(pc)
        expectations.outcomes.update(((0x7586E, 0x75870), (0x7586E, 0x7587A)))
        expectations.slots.update((0x75878, 0x7587C, 0x75C46))
    return expectations


def _is_startup_trampoline_call(
    layout: map_switching.Layout | None,
    state: _TraceState,
    pc: int,
    target: int,
) -> bool:
    if layout is None or layout.eeprom_persistence is None or state.frames:
        return False
    ee = layout.eeprom_persistence
    return (
        target == STARTUP_TRAMPOLINE
        or (ee.startup_cold_return_pc != 0 and pc + 4 == ee.startup_cold_return_pc)
        or (
            ee.startup_shared_pointer
            and ee.startup_warm_return_pc != 0
            and pc + 4 == ee.startup_warm_return_pc
        )
    )


def _validate_adapter_owner(
    pc: int,
    expectations: _PayloadExpectations,
    state: _TraceState,
) -> None:
    if pc not in expectations.adapter_owners:
        return
    owner = expectations.adapter_owners[pc]
    if not state.frames or state.frames[-1][4] not in expectations.stock_targets:
        raise VerificationError(f"adapter lacks its originating invoke frame at {pc:#010x}")
    if owner != expectations.helper_entry and owner != state.frames[-1][4]:
        raise VerificationError(f"adapter enters a different R3 owner at {pc:#010x}")
    if pc in expectations.entries:
        state.frames[-1][3].add(pc)


def _validate_adapter_jump(
    records: Sequence[TraceRecord],
    index: int,
    expectations: _PayloadExpectations,
    state: _TraceState,
) -> None:
    pc = records[index][0]
    if pc not in expectations.jump_targets:
        return
    target = _trace_successor(records, index, delayed=True)
    expected = expectations.jump_targets[pc]
    if expected is None:
        origin = state.frames[-1][4]
        if origin is None:
            raise VerificationError(f"adapter JMP lacks originating R3 owner at {pc:#010x}")
        expected = expectations.stock_targets[origin]
    if target != expected:
        raise VerificationError(
            f"executed adapter JMP at {pc:#010x} reaches {target:#010x}, expected {expected:#010x}"
        )


def _validate_trace_transfers(
    records: Sequence[TraceRecord],
    index: int,
    expectations: _PayloadExpectations,
    state: _TraceState,
    options: PayloadCoverageOptions,
) -> None:
    pc, word, _delay = records[index]
    _validate_adapter_owner(pc, expectations, state)
    if pc in expectations.instructions and (word & 0xFF00 in {0x8900, 0x8B00, 0x8D00, 0x8F00}):
        state.observed_outcomes.add(
            (pc, _trace_successor(records, index, delayed=word & 0xFF00 in {0x8D00, 0x8F00}))
        )
    if pc + 2 in expectations.slots:
        successor = _trace_successor(records, index, delayed=True)
        if options.throttle_cluster and pc in (0x75876, 0x7587A) and successor != 0x75C32:
            raise VerificationError(f"throttle-cluster boundary successor differs at {pc:#x}")
    if pc in expectations.direct_targets:
        target = _trace_successor(records, index, delayed=True)
        if target != expectations.direct_targets[pc]:
            raise VerificationError(f"executed BRA successor differs at {pc:#010x}")
    _validate_adapter_jump(records, index, expectations, state)


def _validate_trace_call_or_return(
    records: Sequence[TraceRecord],
    index: int,
    expectations: _PayloadExpectations,
    state: _TraceState,
    layout: map_switching.Layout | None,
) -> None:
    pc, word, _delay = records[index]
    is_call = word & 0xF0FF == 0x400B or word & 0xF000 == 0xB000
    if is_call:
        target = _trace_successor(records, index, delayed=True)
        if pc in expectations.call_targets and target != expectations.call_targets[pc]:
            raise VerificationError(
                f"executed call at {pc:#010x} reaches {target:#010x}, "
                f"expected {expectations.call_targets[pc]:#010x}"
            )
        if _is_startup_trampoline_call(layout, state, pc, target) and layout is not None:
            startup_entry = layout.code_region_by_key["startup_wrapper"].entry
            state.frames.append((pc, startup_entry, pc + 4, {startup_entry}, None))
        elif state.frames or pc in expectations.instructions or target in expectations.entries:
            state.frames.append(
                (
                    pc,
                    target,
                    pc + 4,
                    {target} & expectations.entries,
                    target if target in expectations.stock_targets else None,
                )
            )
        return
    if word == 0x000B and (state.frames or pc in expectations.instructions):
        target = _trace_successor(records, index, delayed=True)
        if not state.frames:
            raise VerificationError(f"payload return lacks its executed call at {pc:#010x}")
        call, entry, continuation, visited, adapter_origin = state.frames.pop()
        if adapter_origin is not None and pc != expectations.stock_targets[adapter_origin]:
            raise VerificationError(
                f"adapter tail returns outside its stock boundary at {pc:#010x}"
            )
        if target != continuation:
            raise VerificationError(
                f"executed return at {pc:#010x} reaches {target:#010x}, "
                f"expected {continuation:#010x}"
            )
        state.returned.update(visited)
        if entry in expectations.entries or call in expectations.instructions:
            state.call_returns.add((call, entry, continuation))


def _finalize_payload_coverage(
    expectations: _PayloadExpectations,
    state: _TraceState,
) -> dict[str, int]:
    for missing in sorted(expectations.entries - state.seen):
        raise VerificationError(f"uncovered entry {missing:#010x}")
    for pc, target in sorted(expectations.outcomes - state.observed_outcomes):
        raise VerificationError(f"uncovered branch outcome {pc:#010x}->{target:#010x}")
    for missing in sorted(expectations.instructions.keys() - state.seen):
        raise VerificationError(f"uncovered instruction {missing:#010x}")
    if (
        state.frames
        or expectations.entries - state.returned
        or expectations.call_targets.keys() - {row[0] for row in state.call_returns}
    ):
        raise VerificationError("uncovered payload call/return path")
    for missing in sorted(expectations.slots - state.observed_slots):
        raise VerificationError(f"uncovered delay slot {missing:#010x}")
    covered = {
        "entries": len(expectations.entries & state.seen),
        "instructions": len(
            (expectations.instructions.keys() - expectations.fixture_boundary_pcs) & state.seen
        ),
        "outcomes": len(expectations.outcomes & state.observed_outcomes),
        "delay_slots": len(expectations.slots & state.observed_slots),
        "call_return_paths": len(state.call_returns),
    }
    if expectations.fixture_boundary_pcs:
        covered["fixture_boundary_instructions"] = len(
            expectations.fixture_boundary_pcs & state.seen
        )
    return covered


def require_payload_coverage(
    records: Sequence[TraceRecord],
    fixture: bytes | bytearray,
    parsed_by_unit: Mapping[str, core_assembly.ParsedSource],
    invoke_words: Mapping[int, int],
    options: PayloadCoverageOptions,
) -> dict[str, int]:
    """Measure the declared JK08A payload entries and optional bounded prefix."""
    require_map_fixture_bindings(
        fixture,
        options.composed_image,
        parsed_by_unit,
        options.adapter_layout,
        pc_coverage_units=options.pc_coverage_units,
    )
    expectations = _collect_payload_expectations(fixture, parsed_by_unit, options)
    state = _TraceState()
    for index, (pc, word, delay) in enumerate(records):
        if pc < len(fixture) - 1:
            expected = int.from_bytes(fixture[pc : pc + 2], "big")
        elif pc in invoke_words:
            expected = invoke_words[pc]
        else:
            raise VerificationError(
                f"executed PC outside the bound ROM and invoke code: {pc:#010x}"
            )
        if word != expected:
            raise VerificationError(
                f"executed opcode differs at {pc:#010x}: {word:04x} != {expected:04x}"
            )
        state.seen.add(pc)
        if delay:
            if not index or records[index - 1][0] != pc - 2 or records[index - 1][2]:
                raise VerificationError(f"orphan executed delay slot at {pc:#010x}")
            state.observed_slots.add(pc)
            continue
        _validate_trace_transfers(records, index, expectations, state, options)
        _validate_trace_call_or_return(records, index, expectations, state, options.adapter_layout)
    return _finalize_payload_coverage(expectations, state)


def require_int_field(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise VerificationError(f"expected integer for {label}, got {value!r}")
    return value


def require_audit_instructions(audit: object) -> int:
    return require_int_field(getattr(audit, "instructions", None), "audit.instructions")


def _stage_launch_control(*, verbose: bool) -> tuple[dict[str, int], str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            from tools.sh_elf_run import verify_launch_control  # noqa: PLC0415

            with stage("launch_control"):
                result = verify_launch_control.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"Launch Control executable gate failed: {error}") from error
    return {
        "instructions": require_int_field(result["instruction_count"], "instruction_count"),
        "covered": require_int_field(result["covered_instructions"], "covered_instructions"),
    }, buffer.getvalue()


def _stage_can_telemetry(*, verbose: bool) -> tuple[dict[str, int], str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            from tools.sh_elf_run import verify_can_telemetry  # noqa: PLC0415

            with stage("can_telemetry"):
                result = verify_can_telemetry.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"CAN telemetry executable gate failed: {error}") from error
    return {
        "instructions": require_audit_instructions(result["audit"]),
        "dynamic_cases": require_int_field(result["dynamic_cases"], "dynamic_cases"),
    }, buffer.getvalue()


def _stage_rotational_idle(*, verbose: bool) -> tuple[dict[str, int], str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            from tools.sh_elf_run import verify_rotational_idle  # noqa: PLC0415

            with stage("rotational_idle"):
                result = verify_rotational_idle.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"Rotational Idle executable gate failed: {error}") from error
    return {
        "instruction_count": require_int_field(result["instruction_count"], "instruction_count"),
        "covered_instructions": require_int_field(
            result["covered_instructions"], "covered_instructions"
        ),
    }, buffer.getvalue()


def _stage_live_tuning(*, verbose: bool) -> tuple[dict[str, int], str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            from tools.sh_elf_run import verify_live_tuning  # noqa: PLC0415

            with stage("live_tuning"):
                result = verify_live_tuning.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"Live Tuning executable gate failed: {error}") from error
    return {
        "instruction_count": require_int_field(result["instruction_count"], "instruction_count"),
        "covered_instructions": require_int_field(
            result["covered_instructions"], "covered_instructions"
        ),
    }, buffer.getvalue()


def _can_parallelize_native_stages() -> bool:
    if (os.cpu_count() or 1) <= 1:
        return False
    for name in (
        "tools.sh_elf_run.verify_launch_control",
        "tools.sh_elf_run.verify_can_telemetry",
        "tools.sh_elf_run.verify_rotational_idle",
        "tools.sh_elf_run.verify_live_tuning",
    ):
        module = cast("object", sys.modules.get(name))
        if module is not None and not isinstance(module, types.ModuleType):
            return False
    return True
