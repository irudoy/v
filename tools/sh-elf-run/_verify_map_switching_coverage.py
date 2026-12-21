"""PC-trace parsing, fixture binding, and payload coverage checks for map switching."""

from __future__ import annotations

import io
import os
import re
import sys
import types
from contextlib import redirect_stdout
from pathlib import Path

from _verify_map_switching_consumers import (
    RETURN_STUB,
    STARTUP_TRAMPOLINE,
    THROTTLE_CLUSTER_BOUNDARY,
    THROTTLE_CLUSTER_WINDOWS,
    VerificationError,
)
from execution_report import stage

from patches import map_switching_assembly as assembly_model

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


def _map_coverage_units(layout, pc_coverage_units=None):
    units = PC_COVERAGE_UNITS if pc_coverage_units is None else pc_coverage_units
    return tuple(layout.assembly_unit_by_key) if layout is not None else units


def _adapter_coverage_units(layout):
    return ADAPTER_COVERAGE_UNITS + tuple(
        key
        for key in ("secondary_cvtc_adapter", "ignition_state_adapter")
        if layout is not None and key in layout.assembly_unit_by_key
    )


def read_pc_trace(path):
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
    records = []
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


def _trace_successor(records, index, delayed):
    pc = records[index][0]
    following = index + 1
    if delayed:
        if following >= len(records) or records[following][0::2] != (pc + 2, 1):
            raise VerificationError(f"missing executed delay slot at {pc + 2:#010x}")
        following += 1
    if following >= len(records) or records[following][2]:
        raise VerificationError(f"missing executed successor of {pc:#010x}")
    return records[following][0]


def require_map_fixture_bindings(
    fixture, composed_image, parsed_by_unit, layout, *, pc_coverage_units=None
):
    """Bind map instructions and ROM control operands before any execution."""
    if len(fixture) != len(composed_image):
        raise VerificationError("map fixture and composed image extents differ")

    def control_pool(parsed, statement, register):
        literal = assembly_model.PC_RELATIVE_RE.fullmatch(statement.text) if statement else None
        if (
            literal is None
            or literal.group("width") != "l"
            or literal.group("register") != register
        ):
            raise VerificationError("unbound map ROM control operand")
        pool = parsed.labels[literal.group("label")]
        expected = composed_image[pool : pool + 4]
        if len(expected) != 4 or fixture[pool : pool + 4] != expected:
            raise VerificationError(f"map ROM control pool differs at {pool:#010x}")

    for key in _map_coverage_units(layout, pc_coverage_units=pc_coverage_units):
        if key not in parsed_by_unit:
            raise VerificationError(f"missing typed map unit: {key}")
        parsed = parsed_by_unit[key]
        rows = [row for row in parsed.statements if row.kind == "instruction"]
        for row in rows:
            pc = row.address
            if fixture[pc : pc + 2] != composed_image[pc : pc + 2]:
                raise VerificationError(f"simulator changes payload instruction at {pc:#010x}")
            mnemonic = assembly_model._mnemonic(row)
            if mnemonic in {"jsr", "jmp"} and row.text in {"jsr @r0", "jmp @r0"}:
                control_pool(parsed, parsed.statement_by_address.get(pc - 2), "r0")
        if layout is not None and key in _adapter_coverage_units(layout):
            unit = layout.assembly_unit_by_key[key]
            for region_key in unit.code_regions:
                if region_key == "adapter_select_helper":
                    continue
                region = layout.code_region_by_key[region_key]
                first = parsed.statement_by_address.get(region.entry)
                literal = assembly_model.PC_RELATIVE_RE.fullmatch(first.text) if first else None
                if (
                    literal is None
                    or literal.group("width") != "l"
                    or literal.group("register") != "r3"
                ):
                    raise VerificationError(
                        f"adapter lacks its entry R3 binding at {region.entry:#010x}"
                    )
                control_pool(parsed, first, "r3")


def require_payload_coverage(
    records,
    fixture,
    parsed_by_unit,
    invoke_words,
    *,
    composed_image,
    throttle_cluster=False,
    adapter_layout=None,
    pc_coverage_units=None,
):
    """Measure the declared JK08A payload entries and optional bounded prefix."""
    require_map_fixture_bindings(
        fixture,
        composed_image,
        parsed_by_unit,
        adapter_layout,
        pc_coverage_units=pc_coverage_units,
    )
    instructions, entries, outcomes, slots, call_targets = {}, set(), set(), set(), {}
    direct_targets, jump_targets, adapter_owners, stock_targets = {}, {}, {}, {}
    units = _map_coverage_units(adapter_layout, pc_coverage_units=pc_coverage_units)
    adapter_units = _adapter_coverage_units(adapter_layout)
    helper_entry = None
    if adapter_layout is not None:
        helper_entry = adapter_layout.code_region_by_key["adapter_select_helper"].entry
    for key in units:
        parsed = parsed_by_unit[key]
        rows = [row for row in parsed.statements if row.kind == "instruction"]
        if adapter_layout is None:
            entries.add(min(row.address for row in rows))
        else:
            unit = adapter_layout.assembly_unit_by_key[key]
            regions = [adapter_layout.code_region_by_key[name] for name in unit.code_regions]
            entries.update(region.entry for region in regions)
            if key in adapter_units:
                for region in regions:
                    owned = [
                        row for row in rows if region.span.start <= row.address < region.span.end
                    ]
                    adapter_owners.update((row.address, region.entry) for row in owned)
                    if region.entry == helper_entry:
                        checked = owned
                    else:
                        first = owned[0]
                        literal = assembly_model.PC_RELATIVE_RE.fullmatch(first.text)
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
                        stock_targets[region.entry] = int.from_bytes(
                            composed_image[pool : pool + 4], "big"
                        )
                        if (
                            fixture[stock_targets[region.entry] : stock_targets[region.entry] + 4]
                            != RETURN_STUB
                        ):
                            raise VerificationError(
                                "adapter stock boundary is not the declared RTS/NOP stub"
                            )
                        checked = owned[1:]
                    for row in checked:
                        if (
                            "r3" in assembly_model.REGISTER_RE.findall(row.text)
                            and row.text != "jmp @r3"
                        ):
                            raise VerificationError(
                                f"unsupported adapter R3 use at {row.address:#010x}"
                            )
        for row in rows:
            pc = row.address
            instructions[pc] = int.from_bytes(fixture[pc : pc + 2], "big")
            mnemonic = assembly_model._mnemonic(row)
            if mnemonic in assembly_model.DELAYED_CONTROL_MNEMONICS:
                slots.add(pc + 2)
            if mnemonic == "bra":
                direct_targets[pc] = assembly_model._validate_direct_branch_encoding(
                    parsed, row, instructions[pc]
                )
            if key in adapter_units and adapter_layout is not None:
                if mnemonic in {"jsr", "bsr", "bsrf", "braf", "rts", "rte"}:
                    raise VerificationError(f"unsupported adapter transfer at {pc:#010x}")
                if mnemonic == "jmp":
                    if row.text == "jmp @r3":
                        jump_targets[pc] = None  # Inherited from the exact original adapter entry.
                    elif row.text == "jmp @r0":
                        previous = parsed.statement_by_address.get(pc - 2)
                        literal = (
                            assembly_model.PC_RELATIVE_RE.fullmatch(previous.text)
                            if previous
                            else None
                        )
                        if (
                            literal is None
                            or literal.group("width") != "l"
                            or literal.group("register") != "r0"
                        ):
                            raise VerificationError(f"unbound adapter tail target at {pc:#010x}")
                        pool = parsed.labels[literal.group("label")]
                        target = int.from_bytes(composed_image[pool : pool + 4], "big")
                        if target != helper_entry:
                            raise VerificationError(
                                f"adapter tail does not target its helper at {pc:#010x}"
                            )
                        jump_targets[pc] = target
                    else:
                        raise VerificationError(f"unsupported adapter JMP at {pc:#010x}")
            if mnemonic in {"bt", "bf", "bt/s", "bf/s"}:
                target = assembly_model._validate_direct_branch_encoding(
                    parsed, row, instructions[pc]
                )
                outcomes.update(((pc, target), (pc, pc + (4 if mnemonic.endswith("/s") else 2))))
            if mnemonic == "bsr":
                call_targets[pc] = assembly_model._validate_direct_branch_encoding(
                    parsed, row, instructions[pc]
                )
            elif mnemonic == "jsr":
                previous = parsed.statement_by_address.get(pc - 2)
                literal = (
                    assembly_model.PC_RELATIVE_RE.fullmatch(previous.text) if previous else None
                )
                if (
                    literal is None
                    or literal.group("width") != "l"
                    or literal.group("register") != "r0"
                    or row.text != "jsr @r0"
                ):
                    raise VerificationError(f"unbound call target in bounded payload at {pc:#010x}")
                pool = parsed.labels[literal.group("label")]
                call_targets[pc] = int.from_bytes(composed_image[pool : pool + 4], "big")
    fixture_boundary_pcs = set()
    if throttle_cluster:
        entries.add(0x7584E)
        for start, end in (*THROTTLE_CLUSTER_WINDOWS, (0x7587A, 0x7587E)):
            for pc in range(start, end, 2):
                instructions[pc] = int.from_bytes(fixture[pc : pc + 2], "big")
                if start == THROTTLE_CLUSTER_BOUNDARY:
                    fixture_boundary_pcs.add(pc)
        outcomes.update(((0x7586E, 0x75870), (0x7586E, 0x7587A)))
        slots.update((0x75878, 0x7587C, 0x75C46))
    seen, observed_outcomes, observed_slots, returned, call_returns = (
        set(),
        set(),
        set(),
        set(),
        set(),
    )
    frames = []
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
        seen.add(pc)
        if delay:
            if not index or records[index - 1][0] != pc - 2 or records[index - 1][2]:
                raise VerificationError(f"orphan executed delay slot at {pc:#010x}")
            observed_slots.add(pc)
            continue
        if pc in adapter_owners:
            owner = adapter_owners[pc]
            if not frames or frames[-1][4] not in stock_targets:
                raise VerificationError(f"adapter lacks its originating invoke frame at {pc:#010x}")
            if owner != helper_entry and owner != frames[-1][4]:
                raise VerificationError(f"adapter enters a different R3 owner at {pc:#010x}")
            if pc in entries:
                frames[-1][3].add(pc)
        conditional = word & 0xFF00 in {0x8900, 0x8B00, 0x8D00, 0x8F00}
        if pc in instructions and conditional:
            observed_outcomes.add(
                (pc, _trace_successor(records, index, word & 0xFF00 in {0x8D00, 0x8F00}))
            )
        if pc + 2 in slots:
            successor = _trace_successor(records, index, True)
            if throttle_cluster and pc in (0x75876, 0x7587A) and successor != 0x75C32:
                raise VerificationError(f"throttle-cluster boundary successor differs at {pc:#x}")
        if pc in direct_targets:
            target = _trace_successor(records, index, True)
            if target != direct_targets[pc]:
                raise VerificationError(f"executed BRA successor differs at {pc:#010x}")
        if pc in jump_targets:
            target = _trace_successor(records, index, True)
            expected = jump_targets[pc]
            if expected is None:
                expected = stock_targets[frames[-1][4]]
            if target != expected:
                raise VerificationError(
                    f"executed adapter JMP at {pc:#010x} reaches {target:#010x}, expected {expected:#010x}"
                )
        is_call = word & 0xF0FF == 0x400B or word & 0xF000 == 0xB000
        if is_call:
            target = _trace_successor(records, index, True)
            if pc in call_targets and target != call_targets[pc]:
                raise VerificationError(
                    f"executed call at {pc:#010x} reaches {target:#010x}, expected {call_targets[pc]:#010x}"
                )
            if (
                adapter_layout is not None
                and adapter_layout.eeprom_persistence is not None
                and not frames
                and (
                    target == STARTUP_TRAMPOLINE
                    or (
                        adapter_layout.eeprom_persistence.startup_cold_return_pc != 0
                        and pc + 4 == adapter_layout.eeprom_persistence.startup_cold_return_pc
                    )
                    or (
                        adapter_layout.eeprom_persistence.startup_shared_pointer
                        and adapter_layout.eeprom_persistence.startup_warm_return_pc != 0
                        and pc + 4 == adapter_layout.eeprom_persistence.startup_warm_return_pc
                    )
                )
            ):
                startup_entry = adapter_layout.code_region_by_key["startup_wrapper"].entry
                frames.append((pc, startup_entry, pc + 4, {startup_entry}, None))
            elif frames or pc in instructions or target in entries:
                frames.append(
                    (
                        pc,
                        target,
                        pc + 4,
                        {target} & entries,
                        target if target in stock_targets else None,
                    )
                )
        elif word == 0x000B and (frames or pc in instructions):
            target = _trace_successor(records, index, True)
            if not frames:
                raise VerificationError(f"payload return lacks its executed call at {pc:#010x}")
            call, entry, continuation, visited, adapter_origin = frames.pop()
            if adapter_origin is not None and pc != stock_targets[adapter_origin]:
                raise VerificationError(
                    f"adapter tail returns outside its stock boundary at {pc:#010x}"
                )
            if target != continuation:
                raise VerificationError(
                    f"executed return at {pc:#010x} reaches {target:#010x}, expected {continuation:#010x}"
                )
            returned.update(visited)
            if entry in entries or call in instructions:
                call_returns.add((call, entry, continuation))
    for missing in sorted(entries - seen):
        raise VerificationError(f"uncovered entry {missing:#010x}")
    for pc, target in sorted(outcomes - observed_outcomes):
        raise VerificationError(f"uncovered branch outcome {pc:#010x}->{target:#010x}")
    for missing in sorted(instructions.keys() - seen):
        raise VerificationError(f"uncovered instruction {missing:#010x}")
    if frames or entries - returned or call_targets.keys() - {row[0] for row in call_returns}:
        raise VerificationError("uncovered payload call/return path")
    for missing in sorted(slots - observed_slots):
        raise VerificationError(f"uncovered delay slot {missing:#010x}")
    covered = dict(
        entries=len(entries & seen),
        instructions=len((instructions.keys() - fixture_boundary_pcs) & seen),
        outcomes=len(outcomes & observed_outcomes),
        delay_slots=len(slots & observed_slots),
        call_return_paths=len(call_returns),
    )
    if fixture_boundary_pcs:
        covered["fixture_boundary_instructions"] = len(fixture_boundary_pcs & seen)
    return covered


def _stage_launch_control(verbose):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            import verify_launch_control

            with stage("launch_control"):
                result = verify_launch_control.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"Launch Control executable gate failed: {error}") from error
    return {
        "instructions": result["instruction_count"],
        "covered": result["covered_instructions"],
    }, buffer.getvalue()


def _stage_can_telemetry(verbose):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            import verify_can_telemetry

            with stage("can_telemetry"):
                result = verify_can_telemetry.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"CAN telemetry executable gate failed: {error}") from error
    return {
        "instructions": result["audit"].instructions,
        "dynamic_cases": result["dynamic_cases"],
    }, buffer.getvalue()


def _stage_rotational_idle(verbose):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            import verify_rotational_idle

            with stage("rotational_idle"):
                result = verify_rotational_idle.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"Rotational Idle executable gate failed: {error}") from error
    return {
        "instruction_count": result["instruction_count"],
        "covered_instructions": result["covered_instructions"],
    }, buffer.getvalue()


def _stage_live_tuning(verbose):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        try:
            import verify_live_tuning

            with stage("live_tuning"):
                result = verify_live_tuning.verify(verbose=verbose, check_toolchain=False)
        except Exception as error:
            raise VerificationError(f"Live Tuning executable gate failed: {error}") from error
    return {
        "instruction_count": result["instruction_count"],
        "covered_instructions": result["covered_instructions"],
    }, buffer.getvalue()


def _can_parallelize_native_stages():
    if (os.cpu_count() or 1) <= 1:
        return False
    for name in (
        "verify_launch_control",
        "verify_can_telemetry",
        "verify_rotational_idle",
        "verify_live_tuning",
    ):
        module = sys.modules.get(name)
        if module is not None and not isinstance(module, types.ModuleType):
            return False
    return True
