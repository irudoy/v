"""PC-trace coverage, instruction binding, and wire round-trip checks for CAN telemetry."""

from __future__ import annotations

import re

import verify_map_switching as base_verifier

from patches import launch_control_layout
from patches import map_switching_assembly
from patches import map_switching_layout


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


class VerificationError(RuntimeError):
    """Raised when the CAN telemetry executable contract fails."""


def knock_evaluator_stub(address):
    """Build the simulator-only stand-in of the stock knock slice evaluator.

    The stub stores the staged value at the staged destination, counts the
    call, overwrites r0 through r7, and returns. The harness stages the
    offset-binary metric of the evaluated channel, so a wrapper that reads the
    channel state before the stock call observes the stale metric instead.
    """
    if address % 4:
        raise VerificationError(f"knock evaluator stub is not aligned at {address:#x}")
    return EVALUATOR_STUB_CODE + EVALUATOR_STAGE_ADDRESS.to_bytes(4, "big")


def _bounded_capture_callers(parsed_by_unit):
    """Return call sites into measured capture leaves without qualifying their bodies."""
    found = []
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


def _in_measured_region(address, layout):
    for key in ("capture", "completion"):
        for name in _measured_regions(key):
            span = layout.code_region_by_key[name].span
            if span.start <= address < span.end:
                return True
    return False


def _measured_regions(key):
    if key == "capture":
        return CAPTURE_MEASURED_REGIONS
    if key == "completion":
        return COMPLETION_MEASURED_REGIONS
    return None


def _measured_statements(key, parsed, layout):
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


def require_no_hcan_mailbox_movl(parsed_by_unit):
    """Reject prohibited 32-bit mov.l accesses to 16-bit HCAN-II mailbox registers (#288)."""
    hcan_mb_start, hcan_mb_end = 0xFFFFD900, 0xFFFFDE00
    for unit_key, parsed in parsed_by_unit.items():
        if not any(row.kind == "instruction" for row in parsed.statements):
            continue
        mb_labels = {
            label
            for label, value in map_switching_assembly._long_literals(parsed).items()
            if hcan_mb_start <= value < hcan_mb_end
        }
        if not mb_labels:
            continue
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


def require_wrapper_instruction_bytes(fixture, composed, parsed_by_unit, layout):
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
            if map_switching_assembly._mnemonic(row) != "jsr":
                continue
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
                raise VerificationError(
                    f"CAN wrapper call pool is not one typed long at {pool:#010x}"
                )
            if fixture[pool : pool + 4] != composed[pool : pool + 4]:
                raise VerificationError(
                    f"simulator changes CAN wrapper control literal at {pool:#010x}"
                )
    for address, pool in _bounded_capture_callers(parsed_by_unit):
        if fixture[address : address + 4] != composed[address : address + 4]:
            raise VerificationError("simulator changes bounded capture caller")
        if pool is not None and fixture[pool : pool + 4] != composed[pool : pool + 4]:
            raise VerificationError("simulator changes bounded capture caller")


def require_wrapper_coverage(records, fixture, layout, parsed_by_unit, invoke_words):
    """Measure only canonical CAN wrapper entries, loops and call/return paths."""
    evaluator = layout.hook_by_key["knock_margin_latch"].stock
    evaluator_return = evaluator + len(EVALUATOR_STUB_CODE) - 4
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
        and map_switching_assembly._mnemonic(row) == "rts"
    }
    entries = {config_entry}
    request_entry = layout.code_region_by_key["request_frame"].entry
    build_entry = layout.code_region_by_key["build_bank"].entry
    isr_entry = layout.code_region_by_key["sle1_isr"].entry
    isr_span = layout.code_region_by_key["sle1_isr"].span
    startup_region = layout.code_region_by_key.get("startup_wrapper")
    startup_span = getattr(startup_region, "span", None)
    startup_hook = layout.hook_by_key.get("startup_state_clear")
    startup_chain = startup_hook.stock if startup_hook is not None else None
    completion_entry = layout.code_region_by_key["completion"].entry
    capture_callees = {request_entry, build_entry}
    tail_chain = getattr(layout, "variant", "") == "mailbox26-tail-chain"
    stock_isr = layout.hook_by_key["hcan1_sle1_vector"].stock if tail_chain else None
    instructions, outcomes, slots, call_targets, direct_targets, tail_targets, config_calls = (
        {},
        set(),
        set(),
        {},
        {},
        {},
        set(),
    )
    if (
        startup_chain is not None
        and startup_chain
        == launch_control_layout.load_layout().code_region_by_key["startup_wrapper"].entry
    ):
        lc_layout = launch_control_layout.load_layout()
        lc_span = lc_layout.code_region_by_key["startup_wrapper"].span
        ms_startup = map_switching_layout.load_layout().code_region_by_key["startup_wrapper"].entry
        for pc in range(lc_span.start, lc_span.end, 2):
            if pc + 2 <= len(fixture) and int.from_bytes(fixture[pc : pc + 2], "big") == 0x402B:
                tail_targets[pc] = ms_startup
    for key in CAN_COVERAGE_UNITS:
        parsed = parsed_by_unit[key]
        regions = _measured_regions(key)
        if regions is None:
            regions = layout.assembly_unit_by_key[key].code_regions
        entries.update(layout.code_region_by_key[name].entry for name in regions)
        for row in _measured_statements(key, parsed, layout):
            if row.kind != "instruction":
                continue
            pc = row.address
            instructions[pc] = int.from_bytes(fixture[pc : pc + 2], "big")
            mnemonic = map_switching_assembly._mnemonic(row)
            if mnemonic == "jmp":
                in_isr = tail_chain and isr_span.start <= pc < isr_span.end
                in_startup = (
                    startup_span is not None
                    and startup_chain is not None
                    and startup_span.start <= pc < startup_span.end
                )
                if not ((in_isr or in_startup) and row.text == "jmp @r0"):
                    raise VerificationError(f"unsupported CAN wrapper transfer at {pc:#010x}")
                previous = parsed.statement_by_address.get(pc - 2)
                literal = (
                    map_switching_assembly.PC_RELATIVE_RE.fullmatch(previous.text)
                    if previous
                    else None
                )
                if (
                    literal is None
                    or literal.group("width") != "l"
                    or literal.group("register") != "r0"
                ):
                    raise VerificationError(f"unbound CAN wrapper call at {pc:#010x}")
                pool = parsed.labels[literal.group("label")]
                expected_target = stock_isr if in_isr else startup_chain
                if int.from_bytes(fixture[pool : pool + 4], "big") != expected_target:
                    raise VerificationError(
                        f"CAN tail does not target {expected_target:#010x} at {pc:#010x}"
                    )
                tail_targets[pc] = expected_target
                slots.add(pc + 2)
                continue
            if mnemonic == "rte" and not (isr_span.start <= pc < isr_span.end):
                raise VerificationError(f"unsupported CAN wrapper transfer at {pc:#010x}")
            if mnemonic in (
                map_switching_assembly.DIRECT_BRANCH_MNEMONICS
                | map_switching_assembly.INDIRECT_CONTROL_MNEMONICS
            ) - {"bt", "bf", "bra", "bsr", "jsr", "rts", "rte"}:
                raise VerificationError(f"unsupported CAN wrapper transfer at {pc:#010x}")
            if mnemonic in {"bt", "bf", "bra", "bsr"}:
                target = map_switching_assembly._validate_direct_branch_encoding(
                    parsed, row, instructions[pc]
                )
                if mnemonic in {"bt", "bf"}:
                    outcomes.update(((pc, target), (pc, pc + 2)))
                elif mnemonic == "bra":
                    direct_targets[pc] = target
                else:
                    if target == config_entry:
                        call_targets[pc] = target
                        config_calls.add(pc)
                    elif (
                        target in capture_callees
                        or _in_measured_region(target, layout)
                        or target in parsed.labels.values()
                    ):
                        call_targets[pc] = target
                    else:
                        raise VerificationError(f"unsupported CAN BSR target at {pc:#010x}")
            if mnemonic in {"jsr", "rts", "bra", "bsr", "rte"}:
                slots.add(pc + 2)
            if mnemonic == "jsr":
                previous = parsed.statement_by_address.get(pc - 2)
                literal = (
                    map_switching_assembly.PC_RELATIVE_RE.fullmatch(previous.text)
                    if previous
                    else None
                )
                if (
                    row.text != "jsr @r0"
                    or literal is None
                    or literal.group("width") != "l"
                    or literal.group("register") != "r0"
                ):
                    raise VerificationError(f"unbound CAN wrapper call at {pc:#010x}")
                pool = parsed.labels[literal.group("label")]
                target = int.from_bytes(fixture[pool : pool + 4], "big")
                call_targets[pc] = target
                if target == config_entry:
                    config_calls.add(pc)
    if not entries <= instructions.keys() or not private_returns or not config_calls:
        raise VerificationError("CAN entries/private returns lack typed instructions")
    expected_config_returns = {
        (call, config_entry, returned, call + 4)
        for call in config_calls
        for returned in private_returns
    }
    observed_config_returns = set()
    bounded_callers = {address for address, _pool in _bounded_capture_callers(parsed_by_unit)}
    seen, observed_outcomes, observed_slots, returned, call_returns = (
        set(),
        set(),
        set(),
        set(),
        set(),
    )
    frames = []
    for index, (pc, word, delay) in enumerate(records):
        if 0 <= pc < len(fixture) - 1:
            expected = int.from_bytes(fixture[pc : pc + 2], "big")
        elif pc in invoke_words:
            expected = invoke_words[pc]
        else:
            raise VerificationError(f"executed CAN PC outside bound ROM/invoke code at {pc:#010x}")
        if word != expected:
            raise VerificationError(f"executed CAN opcode differs at {pc:#010x}")
        seen.add(pc)
        if delay:
            if not index or records[index - 1][0] != pc - 2 or records[index - 1][2]:
                raise VerificationError(f"orphan CAN delay slot at {pc:#010x}")
            observed_slots.add(pc)
            continue
        if pc == isr_entry and not frames:
            frames.append((None, isr_entry, None))
        if pc in instructions and not frames:
            raise VerificationError(f"CAN wrapper instruction lacks its invoke frame at {pc:#010x}")
        if pc in instructions and word & 0xFF00 in {0x8900, 0x8B00}:
            successor = base_verifier._trace_successor(records, index, False)
            if (pc, successor) not in outcomes:
                raise VerificationError(f"executed CAN conditional successor differs at {pc:#010x}")
            observed_outcomes.add((pc, successor))
        if pc + 2 in slots and word != 0x002B:
            base_verifier._trace_successor(records, index, True)
        if (
            pc in direct_targets
            and base_verifier._trace_successor(records, index, True) != direct_targets[pc]
        ):
            raise VerificationError(f"executed CAN BRA successor differs at {pc:#010x}")
        if (
            pc in tail_targets
            and base_verifier._trace_successor(records, index, True) != tail_targets[pc]
        ):
            raise VerificationError(f"executed CAN SLE1 tail differs at {pc:#010x}")
        is_call = word & 0xF0FF == 0x400B or word & 0xF000 == 0xB000
        if is_call:
            target = base_verifier._trace_successor(records, index, True)
            if pc in call_targets and target != call_targets[pc]:
                raise VerificationError(f"executed CAN callee differs at {pc:#010x}")
            if target == config_entry and pc not in config_calls:
                raise VerificationError(f"unbound CAN config caller at {pc:#010x}")
            if (
                not frames
                and target in entries
                and pc not in invoke_words
                and pc not in bounded_callers
            ):
                raise VerificationError(
                    f"CAN wrapper origin is outside bound invoke code at {pc:#010x}"
                )
            if frames or target in entries or pc in call_targets:
                frames.append((pc, target, pc + 4))
        elif word == 0x002B and pc in instructions:
            following = index + 1
            if following >= len(records) or records[following][0::2] != (pc + 2, 1):
                raise VerificationError(f"missing executed delay slot at {pc + 2:#010x}")
            if not frames:
                raise VerificationError(f"CAN exception return lacks its frame at {pc:#010x}")
            call, entry, continuation = frames.pop()
            if entry != isr_entry or continuation is not None or call is not None:
                raise VerificationError(f"CAN exception return leaves frame {entry:#010x}")
            returned.add(entry)
        elif word == 0x000B and (frames or pc in instructions):
            target = base_verifier._trace_successor(records, index, True)
            if (
                pc not in instructions
                and len(frames) == 1
                and frames[0][1] == isr_entry
                and frames[0][2] is None
            ):
                continue
            if not frames:
                raise VerificationError(f"CAN wrapper return lacks its invoke frame at {pc:#010x}")
            call, entry, continuation = frames.pop()
            if continuation is None or target != continuation:
                raise VerificationError(f"executed CAN return differs at {pc:#010x}")
            if entry == evaluator and pc != evaluator_return:
                raise VerificationError(f"unsupported CAN evaluator return path at {pc:#010x}")
            if entry == config_entry:
                if call not in config_calls or pc not in private_returns:
                    raise VerificationError(f"unsupported CAN config return path at {pc:#010x}")
                observed_config_returns.add((call, entry, pc, continuation))
            if entry in entries:
                returned.add(entry)
            if entry in entries or call in call_targets:
                call_returns.add((call, entry, continuation))
        elif word == 0x002B and tail_chain and pc == stock_isr:
            following = index + 1
            if following >= len(records) or records[following][0::2] != (pc + 2, 1):
                raise VerificationError(f"missing executed delay slot at {pc + 2:#010x}")
            if frames != [(None, isr_entry, None)]:
                raise VerificationError(f"CAN exception return leaves frame at {pc:#010x}")
            frames.pop()
            returned.add(isr_entry)
        elif word == 0x002B and pc not in instructions and frames:
            raise VerificationError(
                f"unsupported transfer in active CAN wrapper frame at {pc:#010x}"
            )
        elif (
            frames
            and pc not in tail_targets
            and (word & 0xFF00 == 0xC300 or word & 0xF0FF in {0x0003, 0x0023, 0x402B})
        ):
            raise VerificationError(
                f"unsupported transfer in active CAN wrapper frame at {pc:#010x}"
            )
    for missing in sorted(entries - seen):
        raise VerificationError(f"uncovered CAN wrapper entry {missing:#010x}")
    for pc, target in sorted(outcomes - observed_outcomes):
        raise VerificationError(f"uncovered CAN wrapper outcome {pc:#010x}->{target:#010x}")
    for missing in sorted(instructions.keys() - seen):
        raise VerificationError(f"uncovered CAN wrapper instruction {missing:#010x}")
    for call, entry, returned_pc, continuation in sorted(
        expected_config_returns - observed_config_returns
    ):
        raise VerificationError(
            f"uncovered CAN config return {call:#010x}->{returned_pc:#010x}->{continuation:#010x}"
        )
    if frames or entries - returned or call_targets.keys() - {row[0] for row in call_returns}:
        raise VerificationError("uncovered CAN wrapper call/return path")
    for missing in sorted(slots - observed_slots):
        raise VerificationError(f"uncovered CAN wrapper delay slot {missing:#010x}")
    for name, entry in (("request", request_entry), ("completion", completion_entry)):
        if not any(
            call in invoke_words and returned_entry == entry
            for call, returned_entry, _continuation in call_returns
        ):
            raise VerificationError(f"uncovered CAN {name} invoke return {entry:#010x}")
    return dict(
        entries=len(entries & seen),
        instructions=len(instructions.keys() & seen),
        outcomes=len(outcomes & observed_outcomes),
        delay_slots=len(slots & observed_slots),
        call_return_paths=len(call_returns),
        config_return_paths=len(observed_config_returns & expected_config_returns),
    )


def _verify_emitted_wire_roundtrip(stdout):
    """Decode the 8-tick Multi-ID + Dynamic Watch stream emitted by SH-2E."""
    from tools.logs import can_telemetry as host_decoder
    from tools.logs import can_telemetry_schema

    wire_frames = re.findall(
        r"^WIRE_FRAME id=0x([0-9a-fA-F]{3}) data=([0-9a-fA-F]{16})$",
        stdout,
        re.MULTILINE,
    )
    if not wire_frames:
        raise VerificationError("CAN harness emitted no WIRE_FRAME records")
    specs = (
        can_telemetry_schema.WatchSlotSpec("w_u32", 0xFFFF3000, 4, False),
        can_telemetry_schema.WatchSlotSpec("w_u16", 0xFFFF3004, 2, False),
        can_telemetry_schema.WatchSlotSpec("w_u8", 0xFFFF3006, 1, False),
        can_telemetry_schema.WatchSlotSpec("w_g1", 0xFFFF3008, 2, False),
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
    watch_seen = {}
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
