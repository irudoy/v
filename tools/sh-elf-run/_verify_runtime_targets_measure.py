"""Measured PC-trace and negative-control verification for relocated runtime targets."""

from __future__ import annotations

import os

import verify_can_telemetry as can_verifier
import verify_map_switching as base_verifier
from elf_storage_layout import ELFStorageError, require_separate_storage

from _verify_runtime_targets_fixture import (
    DUAL_BANK_MMIO_BASE,
    POP_PR_RETURN_STUB,
    VerificationError,
    _simulator_env,
)
from patches import map_switching_assembly


def _stock_warm_binding(target, composed_image, map_image=None):
    """Validate and describe the stock warm-reinit call window for a relocated ROM."""
    ee = target.map_layout.eeprom_persistence
    if ee is None or not ee.startup_warm_return_pc:
        return None
    stock = target.stock_image.data
    hook = next(item for item in target.map_layout.hooks if item.key == "startup_initializer")
    map_wrap = target.map_layout.code_region_by_key["startup_wrapper"].entry
    can_wrap = (
        target.telemetry_layout.code_region_by_key["startup_wrapper"].entry
        if target.telemetry_layout is not None
        else map_wrap
    )
    warm_return = ee.startup_warm_return_pc
    warm_call = warm_return - 4
    if (
        stock[warm_return : warm_return + len(POP_PR_RETURN_STUB)]
        != composed_image[warm_return : warm_return + len(POP_PR_RETURN_STUB)]
    ):
        raise VerificationError(
            f"{target.rom}: composed image alters warm return boundary at {warm_return:#x}"
        )
    if ee.startup_shared_pointer:
        if stock[warm_call : warm_call + 4] != composed_image[warm_call : warm_call + 4]:
            raise VerificationError(
                f"{target.rom}: composed image alters stock warm BSR at {warm_call:#x}"
            )
        bsr_word = int.from_bytes(stock[warm_call : warm_call + 2], "big")
        nop_word = int.from_bytes(stock[warm_call + 2 : warm_call + 4], "big")
        if (bsr_word & 0xF000) != 0xB000 or nop_word != 0x0009:
            raise VerificationError(
                f"{target.rom}: unexpected warm call opcode {bsr_word:04x}/{nop_word:04x} at {warm_call:#x}"
            )
        disp = bsr_word & 0x0FFF
        if disp & 0x0800:
            disp -= 0x1000
        trampoline = warm_call + 4 + disp * 2
        if stock[trampoline : trampoline + 6] != composed_image[trampoline : trampoline + 6]:
            raise VerificationError(
                f"{target.rom}: composed image alters warm trampoline at {trampoline:#x}"
            )
        mov_word = int.from_bytes(stock[trampoline : trampoline + 2], "big")
        jmp_word = int.from_bytes(stock[trampoline + 2 : trampoline + 4], "big")
        tramp_nop = int.from_bytes(stock[trampoline + 4 : trampoline + 6], "big")
        if (mov_word & 0xFF00) != 0xD200 or jmp_word != 0x422B or tramp_nop != 0x0009:
            raise VerificationError(f"{target.rom}: unexpected warm trampoline at {trampoline:#x}")
        cell = ((trampoline + 4) & ~3) + (mov_word & 0xFF) * 4
        if cell != hook.address:
            raise VerificationError(
                f"{target.rom}: warm trampoline loads {cell:#x}, expected shared hook {hook.address:#x}"
            )
        if int.from_bytes(stock[cell : cell + 4], "big") != hook.stock:
            raise VerificationError(f"{target.rom}: stock shared pointer at {cell:#x} differs")
        if int.from_bytes(composed_image[cell : cell + 4], "big") != can_wrap:
            raise VerificationError(
                f"{target.rom}: composed shared pointer at {cell:#x} differs from CAN wrapper {can_wrap:#x}"
            )
        if map_image is not None and int.from_bytes(map_image[cell : cell + 4], "big") != map_wrap:
            raise VerificationError(
                f"{target.rom}: map-stage shared pointer at {cell:#x} differs from map wrapper {map_wrap:#x}"
            )
        return {
            "shared": True,
            "entry": warm_call,
            "call": warm_call,
            "return_pc": warm_return,
            "trampoline": trampoline,
            "cell": cell,
            "stock_callee": hook.stock,
            "can_wrapper": can_wrap,
            "map_wrapper": map_wrap,
        }
    warm_entry = warm_call - 2
    if stock[warm_entry : warm_entry + 6] != composed_image[warm_entry : warm_entry + 6]:
        raise VerificationError(
            f"{target.rom}: composed image alters stock warm load/JSR at {warm_entry:#x}"
        )
    mov_word = int.from_bytes(stock[warm_entry : warm_entry + 2], "big")
    jsr_word = int.from_bytes(stock[warm_call : warm_call + 2], "big")
    nop_word = int.from_bytes(stock[warm_call + 2 : warm_call + 4], "big")
    if (mov_word & 0xFF00) != 0xD100 or jsr_word != 0x410B or nop_word != 0x0009:
        raise VerificationError(f"{target.rom}: unexpected SH7059 warm sequence at {warm_entry:#x}")
    cell = ((warm_entry + 4) & ~3) + (mov_word & 0xFF) * 4
    if cell == hook.address:
        raise VerificationError(
            f"{target.rom}: separate SH7059 warm pointer aliases cold hook {hook.address:#x}"
        )
    stock_ptr = int.from_bytes(stock[cell : cell + 4], "big")
    comp_ptr = int.from_bytes(composed_image[cell : cell + 4], "big")
    if stock_ptr != hook.stock or comp_ptr != hook.stock:
        raise VerificationError(
            f"{target.rom}: SH7059 warm pointer at {cell:#x} differs: stock={stock_ptr:#x} composed={comp_ptr:#x} expected={hook.stock:#x}"
        )
    if map_image is not None and int.from_bytes(map_image[cell : cell + 4], "big") != hook.stock:
        raise VerificationError(
            f"{target.rom}: SH7059 map-stage warm pointer at {cell:#x} differs from stock"
        )
    return {
        "shared": False,
        "entry": warm_entry,
        "call": warm_call,
        "return_pc": warm_return,
        "trampoline": None,
        "cell": cell,
        "stock_callee": hook.stock,
        "can_wrapper": can_wrap,
        "map_wrapper": map_wrap,
    }


def _require_stock_warm_trace(records, target, warm):
    """Require ordered PC trace execution of the stock warm-reinit call window."""
    if warm is None:
        return
    code = target.map_layout.code_region_by_key
    limiter_entry = code["limiter_commit"].entry
    forbidden_entries = {
        code["cruise_free_startup_init"].entry,
        code["eeprom_boot_restore"].entry,
        code["eeprom_task_wrapper"].entry,
    }
    entry_pc = warm["entry"]
    call_pc = warm["call"]
    ret_pc = warm["return_pc"]
    stock_callee = warm["stock_callee"]
    can_wrap = warm["can_wrapper"]
    map_wrap = warm["map_wrapper"]

    windows = []
    idx = 0
    while idx < len(records):
        if records[idx][0] == entry_pc and not records[idx][2]:
            end = idx + 1
            while end < len(records) and not (records[end][0] == ret_pc and not records[end][2]):
                end += 1
            if end + 2 >= len(records):
                raise VerificationError(
                    f"{target.rom}: stock warm window starting at {entry_pc:#010x} never completed return boundary {ret_pc:#010x}"
                )
            windows.append(records[idx : end + 3])
            idx = end + 3
        else:
            idx += 1

    if not windows:
        raise VerificationError(f"uncovered stock warm entry {entry_pc:#010x}")

    expected_ret_edge = [
        (ret_pc, 0x4F26, 0),
        (ret_pc + 2, 0x000B, 0),
        (ret_pc + 4, 0x0009, 1),
    ]
    if warm["shared"]:
        if len(windows) != 2:
            raise VerificationError(
                f"{target.rom}: expected 2 SH7058 stock warm windows (CAN + direct), got {len(windows)}"
            )
        tramp = warm["trampoline"]
        saw_can = False
        saw_direct = False
        for window in windows:
            if window[-3:] != expected_ret_edge:
                raise VerificationError(f"{target.rom}: stock warm return boundary edge differs")
            pcs = [pc for pc, _word, _delay in window]
            if pcs[:5] != [call_pc, call_pc + 2, tramp, tramp + 2, tramp + 4]:
                raise VerificationError(
                    f"{target.rom}: stock warm prefix differs: {[hex(p) for p in pcs[:5]]}"
                )
            if set(pcs) & forbidden_entries:
                raise VerificationError(
                    f"{target.rom}: stock warm window entered cold/periodic code: {sorted(hex(p) for p in set(pcs) & forbidden_entries)}"
                )
            if pcs.count(stock_callee) != 1 or pcs.count(limiter_entry) != 1:
                raise VerificationError(
                    f"{target.rom}: stock warm window call counts differ "
                    f"(stock={pcs.count(stock_callee)}, limiter={pcs.count(limiter_entry)})"
                )
            if pcs.index(stock_callee) >= pcs.index(limiter_entry):
                raise VerificationError(
                    f"{target.rom}: stock warm window called limiter_commit before stock initializer"
                )
            after_tramp = pcs[5]
            if can_wrap != map_wrap and after_tramp == can_wrap:
                if (
                    pcs.count(can_wrap) != 1
                    or pcs.count(map_wrap) != 1
                    or pcs.index(can_wrap) >= pcs.index(map_wrap)
                ):
                    raise VerificationError(
                        f"{target.rom}: CAN-wrapped warm window did not chain once CAN -> Map startup"
                    )
                saw_can = True
            elif after_tramp == map_wrap:
                if (can_wrap != map_wrap and can_wrap in pcs) or pcs.count(map_wrap) != 1:
                    raise VerificationError(
                        f"{target.rom}: direct warm window unexpectedly entered CAN wrapper or repeated map wrapper"
                    )
                saw_direct = True
            else:
                raise VerificationError(
                    f"{target.rom}: stock warm trampoline jumped to unexpected target {after_tramp:#010x}"
                )
        if can_wrap != map_wrap:
            if not (saw_can and saw_direct):
                raise VerificationError(
                    f"{target.rom}: stock warm trace missing route (can={saw_can}, direct={saw_direct})"
                )
        elif not saw_direct:
            raise VerificationError(f"{target.rom}: stock warm trace missing direct route")
    else:
        if len(windows) != 1:
            raise VerificationError(
                f"{target.rom}: expected 1 SH7059 stock warm bypass window, got {len(windows)}"
            )
        window = windows[0]
        expected_bypass = [
            (entry_pc, 0),
            (call_pc, 0),
            (call_pc + 2, 1),
            (stock_callee, 0),
            (stock_callee + 2, 1),
            (ret_pc, 0),
            (ret_pc + 2, 0),
            (ret_pc + 4, 1),
        ]
        actual_bypass = [(pc, delay) for pc, _word, delay in window]
        if actual_bypass != expected_bypass or window[-3:] != expected_ret_edge:
            raise VerificationError(
                f"{target.rom}: SH7059 stock warm bypass trace differs: {actual_bypass}"
            )


def _can_omissions(layout, parsed, fixture):
    """Shared harness edits that each remove one measured telemetry outcome."""
    control = parsed["control"]
    config_entry = control.labels["telemetry_control_config_valid"]
    magic = next(
        row
        for row in control.statements
        if row.kind == "instruction"
        and row.address >= config_entry
        and map_switching_assembly._mnemonic(row) == "bf"
    )
    magic_word = int.from_bytes(fixture[magic.address : magic.address + 2], "big")
    magic_target = map_switching_assembly._validate_direct_branch_encoding(
        control, magic, magic_word
    )
    capture = parsed["capture"]
    measured_capture = can_verifier._measured_statements("capture", capture, layout)
    zero = next(
        row
        for row in measured_capture
        if row.kind == "instruction"
        and row.text == "bt telemetry_margin_return"
        and capture.statement_by_address[row.address - 2].text == "tst r4,r4"
    )
    zero_word = int.from_bytes(fixture[zero.address : zero.address + 2], "big")
    zero_target = map_switching_assembly._validate_direct_branch_encoding(capture, zero, zero_word)
    clamp = next(
        row
        for row in measured_capture
        if row.kind == "instruction" and row.text == "bf telemetry_build_context_valid"
    )
    capture_fail = min(
        (
            row
            for row in measured_capture
            if row.kind == "instruction" and row.text == "bf telemetry_capture_return"
        ),
        key=lambda row: row.address,
    )
    capture_word = int.from_bytes(fixture[capture_fail.address : capture_fail.address + 2], "big")
    capture_target = map_switching_assembly._validate_direct_branch_encoding(
        capture, capture_fail, capture_word
    )
    completion = parsed["completion"]
    measured_completion = can_verifier._measured_statements("completion", completion, layout)
    idle_ack = next(
        row
        for row in measured_completion
        if row.kind == "instruction" and row.text == "bt telemetry_completion_busy_valid"
    )
    request_entry = layout.code_region_by_key["request_page"].entry
    request_copy = (
        "{{\n        size_t index;\n        for (index = 0; index < 8; ++index)\n"
        "            ram_pointer(MAILBOX_DATA)[index] = ram_pointer({bank})[{offset} + index];\n    }}"
    )
    isr_standin = (
        "{\n        size_t index;\n        for (index = 0; index < 8; ++index)\n"
        "            registers[index] = (uint32_t)index + 1U;\n"
        "        if (((txack | aback) & MAILBOX26_MASK) != 0)\n"
        "            write_u16(ram_pointer(IRR1), 0x0100);\n    }"
    )

    def one(name, old, new, reason):
        return name, ((old, new),), reason

    return (
        one(
            "main",
            "(void)invoke_r4(MAIN_WRAPPER, 0);",
            "(void)invoke_r4(CONTROL_POLL, 0);\n    (void)invoke_r4(CAPTURE, 0);",
            f"uncovered CAN wrapper entry {layout.code_region_by_key['main_wrapper'].entry:#010x}",
        ),
        one(
            "config-magic",
            "mutate_configuration(mutation);\n    (void)invoke_r4(CONTROL_POLL, 0);",
            "mutate_configuration(mutation);\n    if (mutation != CONFIG_MAGIC)\n"
            "        (void)invoke_r4(CONTROL_POLL, 0);",
            f"uncovered CAN wrapper outcome {magic.address:#010x}->{magic_target:#010x}",
        ),
        one(
            "margin-zero",
            "(void)invoke_r4(KNOCK_MARGIN_WRAPPER, 0);",
            "(void)invoke_r4((selector == 0 && primary == 0 && channel == 0) ? "
            f"{layout.hook_by_key['knock_margin_latch'].stock:#010x}U : KNOCK_MARGIN_WRAPPER, 0);",
            f"uncovered CAN wrapper outcome {zero.address:#010x}->{zero_target:#010x}",
        ),
        (
            "request-page",
            (
                (
                    '(void)invoke_r4(REQUEST_PAGE, 0);\n    if (!expect_bytes(\n            "request-a"',
                    request_copy.format(bank="BANK_A", offset=80)
                    + '\n    if (!expect_bytes(\n            "request-a"',
                ),
                (
                    '(void)invoke_r4(REQUEST_PAGE, 0);\n    if (!expect_bytes(\n            "request-b"',
                    request_copy.format(bank="BANK_B", offset=32)
                    + '\n    if (!expect_bytes(\n            "request-b"',
                ),
            ),
            f"uncovered CAN request invoke return {request_entry:#010x}",
        ),
        one(
            "build-clamp",
            "    state[6] = 0xFF;\n",
            "    state[6] = 0;\n",
            f"uncovered CAN wrapper outcome {clamp.address:#010x}->{clamp.address + 2:#010x}",
        ),
        one(
            "capture-magic",
            "        mutate_configuration(mutation);\n        (void)invoke_r4(CAPTURE, 0);",
            "        mutate_configuration(mutation);\n"
            "        if (mutation != CONFIG_MAGIC)\n"
            "            (void)invoke_r4(CAPTURE, 0);",
            f"uncovered CAN wrapper outcome {capture_fail.address:#010x}->{capture_target:#010x}",
        ),
        one(
            "ack-idle",
            "    state[3] = 4;\n    signal_ack(MAILBOX26_MASK);\n"
            "    (void)invoke_r4(COMPLETION, 0);\n",
            "    state[3] = 4;\n    signal_ack(MAILBOX26_MASK);\n",
            f"uncovered CAN wrapper outcome {idle_ack.address:#010x}->{idle_ack.address + 2:#010x}",
        ),
        one(
            "sle1-entry",
            "    invoke_exception_probe(registers);",
            "    " + isr_standin,
            f"uncovered CAN wrapper entry {layout.code_region_by_key['sle1_isr'].entry:#010x}",
        ),
    )


def _measure_can_telemetry(
    target,
    source,
    command,
    invoke,
    elf,
    fixture,
    composed,
    parsed,
    build_dir,
    marker,
):
    """Trace one relocated telemetry harness and require its measured regions."""
    rom = target.rom
    layout = target.telemetry_layout
    can_verifier.require_wrapper_instruction_bytes(fixture, composed, parsed, layout)
    snapshot = source.read_text(encoding="utf-8")

    def execute(path):
        try:
            ranges, invokes = base_verifier._invoke_trace_bindings(path, invoke, fixture, build_dir)
            trace = build_dir / f"{path.stem}.pc-trace"
            environment = _simulator_env(
                os.environ,
                trace_file=trace,
                trace_ranges=",".join(
                    f"{begin:x}:{end:x}" for begin, end in ((0, len(fixture)), *ranges)
                ),
            )
            before = path.read_bytes()
            result = base_verifier.run_command(
                [base_verifier.RUN, f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k", path],
                timeout=180,
                env=environment,
            )
            if path.read_bytes() != before:
                raise VerificationError(f"{rom} telemetry ELF changes during execution")
            records = base_verifier.read_pc_trace(trace)
        except base_verifier.VerificationError as error:
            raise VerificationError(f"{rom} telemetry execution binding: {error}") from error
        return result, records, invokes

    def coverage(records, invokes):
        try:
            return can_verifier.require_wrapper_coverage(records, fixture, layout, parsed, invokes)
        except can_verifier.VerificationError as error:
            raise VerificationError(f"{rom} telemetry coverage: {error}") from error

    result, records, invokes = execute(elf)
    covered = coverage(records, invokes)
    if marker not in result.stdout:
        detail = result.stdout.rstrip()
        raise VerificationError(
            f"{rom} telemetry lacks its semantic PASS marker" + (f"\n{detail}" if detail else "")
        )
    negatives = []
    for name, edits, reason in _can_omissions(layout, parsed, fixture):
        text = snapshot
        for old, new in edits:
            if text.count(old) != 1:
                raise VerificationError(f"{rom} telemetry negative lacks its unique {name} edit")
            text = text.replace(old, new, 1)
        negative_source = build_dir / f"{rom.lower()}-can-no-{name}.c"
        negative_source.write_text(text, encoding="utf-8")
        negative_elf = build_dir / f"{rom.lower()}-can-no-{name}.elf"
        negative_command = list(command)
        negative_command[negative_command.index("-o") + 1] = negative_elf
        negative_command[negative_command.index(source)] = negative_source
        base_verifier.run_command(negative_command, timeout=120)
        try:
            require_separate_storage(negative_elf, ((base_verifier.TEST_RAM_BASE, 65536),))
        except (ELFStorageError, OSError) as error:
            raise VerificationError(
                f"{rom} telemetry negative ELF storage separation: {error}"
            ) from error
        negative, records, invokes = execute(negative_elf)
        if marker not in negative.stdout:
            detail = negative.stdout.rstrip()
            raise VerificationError(
                f"{rom} telemetry negative loses its semantic PASS marker"
                + (f"\n{detail}" if detail else "")
            )
        try:
            coverage(records, invokes)
        except VerificationError as error:
            if str(error) != f"{rom} telemetry coverage: {reason}":
                raise VerificationError(
                    f"{rom} telemetry negative fails outside its omitted outcome: {error}"
                ) from error
        else:
            raise VerificationError(f"{rom} telemetry coverage accepts the omitted {name} case")
        if negative_source.read_text(encoding="utf-8") != text:
            raise VerificationError(f"{rom} telemetry negative source changes during execution")
        negatives.append(
            f"VQ_SH_ELF_RUNTIME_CAN_NEGATIVE status=PASS rom={rom} omitted={name} {reason}"
        )
    if source.read_text(encoding="utf-8") != snapshot:
        raise VerificationError(f"{rom} rendered telemetry source changes during execution")
    scope = ",".join(
        (
            "wrappers",
            "control",
            *can_verifier.CAPTURE_MEASURED_REGIONS,
            *can_verifier.COMPLETION_MEASURED_REGIONS,
        )
    )
    report = f"VQ_SH_ELF_RUNTIME_CAN_COVERAGE status=PASS rom={rom} scope={scope} " + " ".join(
        f"{key}={value}" for key, value in covered.items()
    )
    return "\n".join((result.stdout.strip(), report, *negatives))


def _measure_map_switching(
    target,
    source,
    source_snapshot,
    command,
    objects,
    output,
    fixture,
    composed_image,
    map_parsed,
    build_dir,
    marker,
    *,
    dual_bank_mmio,
    sim_layout,
    dual_mmio_size,
    storage_regions,
):
    """Trace one relocated map-switching harness and enforce negative omissions."""

    def execute(elf):
        try:
            base_verifier.require_map_fixture_bindings(
                fixture, composed_image, map_parsed, target.map_layout
            )
            ranges, invokes = base_verifier._invoke_trace_bindings(
                elf, objects[0], fixture, build_dir
            )
            trace = build_dir / f"{elf.stem}.pc-trace"
            environment = _simulator_env(
                os.environ,
                trace_file=trace,
                trace_ranges=",".join(
                    f"{begin:x}:{end:x}" for begin, end in ((0, len(fixture)), *ranges)
                ),
                dual_bank_mmio=dual_bank_mmio,
                sim_layout=sim_layout,
                eeprom_layout=getattr(target.map_layout, "eeprom_persistence", None),
            )
            run_args = [
                base_verifier.RUN,
                f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
            ]
            if dual_bank_mmio:
                run_args.append(f"--memory-region={base_verifier.M95320_BASE:#x},8k")
                run_args.append(
                    f"--memory-region={DUAL_BANK_MMIO_BASE:#x},{dual_mmio_size // 1024}k"
                )
            run_args.append(elf)
            before = elf.read_bytes()
            result = base_verifier.run_command(run_args, timeout=180, env=environment)
            if elf.read_bytes() != before:
                raise VerificationError(f"{target.rom} map ELF changes during execution")
            records = base_verifier.read_pc_trace(trace)
        except base_verifier.VerificationError as error:
            raise VerificationError(f"{target.rom} map execution binding: {error}") from error
        return result, records, invokes

    warm_binding = None
    if dual_bank_mmio:
        warm_binding = _stock_warm_binding(target, composed_image)

    def coverage(records, invokes):
        covered_map = base_verifier.require_payload_coverage(
            records,
            fixture,
            map_parsed,
            invokes,
            composed_image=composed_image,
            adapter_layout=target.map_layout,
        )
        _require_stock_warm_trace(records, target, warm_binding)
        return covered_map

    result, records, invokes = execute(output)
    try:
        covered = coverage(records, invokes)
    except (base_verifier.VerificationError, VerificationError) as error:
        raise VerificationError(f"{target.rom} map coverage: {error}") from error
    if marker not in result.stdout:
        raise VerificationError(f"{target.rom} map lacks its semantic PASS marker")
    layout = target.map_layout

    def entry(key):
        return min(
            layout.code_region_by_key[region].entry
            for region in layout.assembly_unit_by_key[key].code_regions
        )

    adapter_entries = [entry(key) for key in base_verifier._adapter_coverage_units(layout)]
    omissions = [
        (
            "limiter",
            (
                ("if (!run_limiter_cases())", "if (!run_stock_warm_reinit_cases())")
                if warm_binding is not None and warm_binding["shared"]
                else ("if (!run_limiter_cases())",)
            ),
            f"uncovered entry {entry('startup_wrapper'):#010x}",
        ),
        (
            "adapters",
            ("if (!run_adapter_cases())",),
            f"uncovered entry {min(adapter_entries):#010x}",
        ),
        (
            "selector",
            ("if (!run_selector_cases())",),
            f"uncovered entry {entry('selector_host'):#010x}",
        ),
        (
            "feedback",
            ("if (!run_feedback_cases(&feedback_invocations))",),
            f"uncovered entry {entry('cruise_feedback_wrapper'):#010x}",
        ),
    ]
    if layout.cruise_free is not None:
        omissions.append(
            (
                "cruise-free",
                ("if (!run_cruise_free_cases())",),
                f"uncovered entry {layout.code_region_by_key['stationary_rx_wrapper'].entry:#010x}",
            )
        )
    if layout.eeprom_persistence is not None:
        omissions.append(
            (
                "eeprom",
                ("if (!run_eeprom_cases())",),
                f"uncovered entry {layout.code_region_by_key['eeprom_task_wrapper'].entry:#010x}",
            )
        )
    if warm_binding is not None:
        omissions.append(
            (
                "stock-warm",
                ("if (!run_stock_warm_reinit_cases())",),
                f"uncovered stock warm entry {warm_binding['entry']:#010x}",
            )
        )
    negatives = []
    for omitted, calls, expected_reason in omissions:
        negative_text = source_snapshot
        for call in calls:
            if negative_text.count(call) != 1:
                raise VerificationError(
                    f"{target.rom} negative lacks its unique {omitted} call {call!r}"
                )
            negative_text = negative_text.replace(call, call.replace("if (", "if (0 && ", 1))
        negative_source = build_dir / f"{target.rom.lower()}-no-{omitted}-cases.c"
        negative_source.write_text(negative_text, encoding="utf-8")
        negative_elf = build_dir / f"{target.rom.lower()}-no-{omitted}-cases.elf"
        negative_command = list(command)
        negative_command[negative_command.index("-o") + 1] = negative_elf
        negative_command[negative_command.index(source)] = negative_source
        base_verifier.run_command(negative_command, timeout=120)
        try:
            require_separate_storage(negative_elf, storage_regions)
        except (ELFStorageError, OSError) as error:
            raise VerificationError(
                f"{target.rom} negative ELF storage separation: {error}"
            ) from error
        negative, records, invokes = execute(negative_elf)
        if marker not in negative.stdout:
            raise VerificationError(f"{target.rom} negative loses its semantic PASS marker")
        try:
            coverage(records, invokes)
        except (base_verifier.VerificationError, VerificationError) as error:
            if str(error) != expected_reason:
                raise VerificationError(
                    f"{target.rom} negative fails outside its omitted entry: {error}"
                ) from error
        else:
            raise VerificationError(f"{target.rom} coverage accepts the omitted {omitted} cases")
        if negative_source.read_text(encoding="utf-8") != negative_text:
            raise VerificationError(f"{target.rom} negative source changes during execution")
        negatives.append(
            f"VQ_SH_ELF_RUNTIME_MAP_NEGATIVE status=PASS rom={target.rom} omitted={omitted} {expected_reason}"
        )
    if source.read_text(encoding="utf-8") != source_snapshot:
        raise VerificationError(f"{target.rom} rendered source changes during execution")
    scope = ",".join(layout.assembly_unit_by_key)
    report = f"VQ_SH_ELF_RUNTIME_MAP_COVERAGE status=PASS rom={target.rom} scope={scope} "
    report += " ".join(f"{key}={value}" for key, value in covered.items())
    return "\n".join((result.stdout.strip(), report, *negatives))
