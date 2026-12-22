"""Measured PC-trace and negative-control verification for relocated runtime targets."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

import verify_can_telemetry as can_verifier
import verify_map_switching as base_verifier
from _verify_runtime_targets_fixture import (
    DUAL_BANK_MMIO_BASE,
    VerificationError,
    WarmBinding,
    _simulator_env,
)
from _verify_runtime_targets_warm import _require_stock_warm_trace, _stock_warm_binding
from elf_storage_layout import ELFStorageError, require_separate_storage

from patches.map_switching import map_switching_assembly

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path
    from subprocess import CompletedProcess

    from patches import runtime_targets
    from patches.can_telemetry import can_telemetry_layout
    from patches.map_switching import map_switching_layout

__all__ = [
    "CanMeasureContext",
    "MapMeasureContext",
    "_can_omissions",
    "_measure_can_telemetry",
    "_measure_map_switching",
    "_require_stock_warm_trace",
    "_stock_warm_binding",
]

TraceRecord = tuple[int, int, int]
_ExecuteResult = tuple["CompletedProcess[str]", list[TraceRecord], dict[int, int]]


@dataclass(frozen=True)
class CanMeasureContext:
    target: runtime_targets.RuntimeTarget
    source: Path
    command: Sequence[str | Path]
    invoke: Path
    elf: Path
    fixture: bytes | bytearray
    composed: bytes | bytearray
    parsed: Mapping[str, map_switching_assembly.ParsedSource]
    build_dir: Path
    marker: str


@dataclass(frozen=True)
class MapMeasureContext:
    target: runtime_targets.RuntimeTarget
    source: Path
    source_snapshot: str
    command: Sequence[str | Path]
    objects: Sequence[Path]
    output: Path
    fixture: bytes | bytearray
    composed_image: bytes | bytearray
    map_parsed: Mapping[str, map_switching_assembly.ParsedSource]
    build_dir: Path
    marker: str
    dual_bank_mmio: bool
    sim_layout: str
    dual_mmio_size: int
    storage_regions: Sequence[tuple[int, int]]


def _can_omissions(
    layout: can_telemetry_layout.Layout,
    parsed: Mapping[str, map_switching_assembly.ParsedSource],
    fixture: bytes | bytearray,
) -> tuple[tuple[str, tuple[tuple[str, str], ...], str], ...]:
    """Shared harness edits that each remove one measured telemetry outcome."""
    control = parsed["control"]
    config_entry = control.labels["telemetry_control_config_valid"]
    magic = next(
        row
        for row in control.statements
        if row.kind == "instruction"
        and row.address >= config_entry
        and map_switching_assembly._mnemonic(row) == "bf"  # noqa: SLF001
    )
    magic_word = int.from_bytes(fixture[magic.address : magic.address + 2], "big")
    magic_target = map_switching_assembly._validate_direct_branch_encoding(  # noqa: SLF001
        control, magic, magic_word
    )
    capture = parsed["capture"]
    measured_capture = can_verifier._measured_statements("capture", capture, layout)  # noqa: SLF001
    zero = next(
        row
        for row in measured_capture
        if row.kind == "instruction"
        and row.text == "bt telemetry_margin_return"
        and capture.statement_by_address[row.address - 2].text == "tst r4,r4"
    )
    zero_word = int.from_bytes(fixture[zero.address : zero.address + 2], "big")
    zero_target = map_switching_assembly._validate_direct_branch_encoding(  # noqa: SLF001
        capture, zero, zero_word
    )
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
    capture_target = map_switching_assembly._validate_direct_branch_encoding(  # noqa: SLF001
        capture, capture_fail, capture_word
    )
    completion = parsed["completion"]
    measured_completion = can_verifier._measured_statements(  # noqa: SLF001
        "completion", completion, layout
    )
    idle_ack = next(
        row
        for row in measured_completion
        if row.kind == "instruction" and row.text == "bt telemetry_completion_busy_valid"
    )
    request_entry = layout.code_region_by_key["request_page"].entry
    request_copy = (
        "{{\n        size_t index;\n        for (index = 0; index < 8; ++index)\n"
        "            ram_pointer(MAILBOX_DATA)[index] = "
        "ram_pointer({bank})[{offset} + index];\n    }}"
    )
    isr_standin = (
        "{\n        size_t index;\n        for (index = 0; index < 8; ++index)\n"
        "            registers[index] = (uint32_t)index + 1U;\n"
        "        if (((txack | aback) & MAILBOX26_MASK) != 0)\n"
        "            write_u16(ram_pointer(IRR1), 0x0100);\n    }"
    )

    def one(name: str, old: str, new: str, reason: str) -> tuple[str, tuple[tuple[str, str]], str]:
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
                    (
                        "(void)invoke_r4(REQUEST_PAGE, 0);\n"
                        '    if (!expect_bytes(\n            "request-a"'
                    ),
                    request_copy.format(bank="BANK_A", offset=80)
                    + '\n    if (!expect_bytes(\n            "request-a"',
                ),
                (
                    (
                        "(void)invoke_r4(REQUEST_PAGE, 0);\n"
                        '    if (!expect_bytes(\n            "request-b"'
                    ),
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


def _run_can_negative_omissions(
    ctx: CanMeasureContext,
    layout: can_telemetry_layout.Layout,
    snapshot: str,
    execute_fn: Callable[[Path], _ExecuteResult],
    coverage_fn: Callable[[Sequence[TraceRecord], Mapping[int, int]], dict[str, int]],
) -> list[str]:
    rom = ctx.target.rom
    negatives: list[str] = []
    for name, edits, reason in _can_omissions(layout, ctx.parsed, ctx.fixture):
        text = snapshot
        for old, new in edits:
            if text.count(old) != 1:
                raise VerificationError(f"{rom} telemetry negative lacks its unique {name} edit")
            text = text.replace(old, new, 1)
        negative_source = ctx.build_dir / f"{rom.lower()}-can-no-{name}.c"
        negative_source.write_text(text, encoding="utf-8")
        negative_elf = ctx.build_dir / f"{rom.lower()}-can-no-{name}.elf"
        negative_command = list(ctx.command)
        negative_command[negative_command.index("-o") + 1] = negative_elf
        negative_command[negative_command.index(ctx.source)] = negative_source
        base_verifier.run_command(negative_command, timeout=120)
        try:
            require_separate_storage(negative_elf, ((base_verifier.TEST_RAM_BASE, 65536),))
        except (ELFStorageError, OSError) as error:
            raise VerificationError(
                f"{rom} telemetry negative ELF storage separation: {error}"
            ) from error
        negative, records, invokes = execute_fn(negative_elf)
        if ctx.marker not in negative.stdout:
            detail = negative.stdout.rstrip()
            raise VerificationError(
                f"{rom} telemetry negative loses its semantic PASS marker"
                + (f"\n{detail}" if detail else "")
            )
        try:
            coverage_fn(records, invokes)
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
    return negatives


def _measure_can_telemetry(ctx: CanMeasureContext) -> str:
    """Trace one relocated telemetry harness and require its measured regions."""
    rom = ctx.target.rom
    layout = ctx.target.telemetry_layout
    if layout is None:
        raise VerificationError(f"{rom}: telemetry measurement requires telemetry_layout")
    can_verifier.require_wrapper_instruction_bytes(ctx.fixture, ctx.composed, ctx.parsed, layout)
    snapshot = ctx.source.read_text(encoding="utf-8")

    def execute(path: Path) -> _ExecuteResult:
        try:
            ranges, invokes = base_verifier._invoke_trace_bindings(  # noqa: SLF001
                path, ctx.invoke, ctx.fixture, ctx.build_dir
            )
            trace = ctx.build_dir / f"{path.stem}.pc-trace"
            environment = _simulator_env(
                os.environ,
                trace_file=trace,
                trace_ranges=",".join(
                    f"{begin:x}:{end:x}" for begin, end in ((0, len(ctx.fixture)), *ranges)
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

    def coverage(records: Sequence[TraceRecord], invokes: Mapping[int, int]) -> dict[str, int]:
        try:
            return dict(
                can_verifier.require_wrapper_coverage(
                    records, ctx.fixture, layout, ctx.parsed, invokes
                )
            )
        except can_verifier.VerificationError as error:
            raise VerificationError(f"{rom} telemetry coverage: {error}") from error

    result, records, invokes = execute(ctx.elf)
    covered = coverage(records, invokes)
    if ctx.marker not in result.stdout:
        detail = result.stdout.rstrip()
        raise VerificationError(
            f"{rom} telemetry lacks its semantic PASS marker" + (f"\n{detail}" if detail else "")
        )
    negatives = _run_can_negative_omissions(ctx, layout, snapshot, execute, coverage)
    if ctx.source.read_text(encoding="utf-8") != snapshot:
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


def _map_runtime_omissions(
    layout: map_switching_layout.Layout,
    warm_binding: WarmBinding | None,
) -> list[tuple[str, tuple[str, ...], str]]:
    def entry(key: str) -> int:
        return min(
            layout.code_region_by_key[region].entry
            for region in layout.assembly_unit_by_key[key].code_regions
        )

    adapter_entries = [
        entry(key)
        for key in base_verifier._adapter_coverage_units(layout)  # noqa: SLF001
    ]
    omissions: list[tuple[str, tuple[str, ...], str]] = [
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
    return omissions


def _run_map_negative_omissions(
    ctx: MapMeasureContext,
    warm_binding: WarmBinding | None,
    execute_fn: Callable[[Path], _ExecuteResult],
    coverage_fn: Callable[[Sequence[TraceRecord], Mapping[int, int]], dict[str, int]],
) -> list[str]:
    rom = ctx.target.rom
    negatives: list[str] = []
    for omitted, calls, expected_reason in _map_runtime_omissions(
        ctx.target.map_layout, warm_binding
    ):
        negative_text = ctx.source_snapshot
        for call in calls:
            if negative_text.count(call) != 1:
                raise VerificationError(f"{rom} negative lacks its unique {omitted} call {call!r}")
            negative_text = negative_text.replace(call, call.replace("if (", "if (0 && ", 1))
        negative_source = ctx.build_dir / f"{rom.lower()}-no-{omitted}-cases.c"
        negative_source.write_text(negative_text, encoding="utf-8")
        negative_elf = ctx.build_dir / f"{rom.lower()}-no-{omitted}-cases.elf"
        negative_command = list(ctx.command)
        negative_command[negative_command.index("-o") + 1] = negative_elf
        negative_command[negative_command.index(ctx.source)] = negative_source
        base_verifier.run_command(negative_command, timeout=120)
        try:
            require_separate_storage(negative_elf, ctx.storage_regions)
        except (ELFStorageError, OSError) as error:
            raise VerificationError(f"{rom} negative ELF storage separation: {error}") from error
        negative, records, invokes = execute_fn(negative_elf)
        if ctx.marker not in negative.stdout:
            raise VerificationError(f"{rom} negative loses its semantic PASS marker")
        try:
            coverage_fn(records, invokes)
        except (base_verifier.VerificationError, VerificationError) as error:
            if str(error) != expected_reason:
                raise VerificationError(
                    f"{rom} negative fails outside its omitted entry: {error}"
                ) from error
        else:
            raise VerificationError(f"{rom} coverage accepts the omitted {omitted} cases")
        if negative_source.read_text(encoding="utf-8") != negative_text:
            raise VerificationError(f"{rom} negative source changes during execution")
        negatives.append(
            f"VQ_SH_ELF_RUNTIME_MAP_NEGATIVE status=PASS rom={rom} "
            f"omitted={omitted} {expected_reason}"
        )
    return negatives


def _measure_map_switching(ctx: MapMeasureContext) -> str:
    """Trace one relocated map-switching harness and enforce negative omissions."""
    rom = ctx.target.rom

    def execute(elf: Path) -> _ExecuteResult:
        try:
            base_verifier.require_map_fixture_bindings(
                ctx.fixture, ctx.composed_image, ctx.map_parsed, ctx.target.map_layout
            )
            ranges, invokes = base_verifier._invoke_trace_bindings(  # noqa: SLF001
                elf, ctx.objects[0], ctx.fixture, ctx.build_dir
            )
            trace = ctx.build_dir / f"{elf.stem}.pc-trace"
            environment = _simulator_env(
                os.environ,
                trace_file=trace,
                trace_ranges=",".join(
                    f"{begin:x}:{end:x}" for begin, end in ((0, len(ctx.fixture)), *ranges)
                ),
                dual_bank_mmio=ctx.dual_bank_mmio,
                sim_layout=ctx.sim_layout,
                eeprom_layout=getattr(ctx.target.map_layout, "eeprom_persistence", None),
            )
            run_args: list[str | Path] = [
                base_verifier.RUN,
                f"--memory-region={base_verifier.TEST_RAM_BASE:#x},64k",
            ]
            if ctx.dual_bank_mmio:
                run_args.append(f"--memory-region={base_verifier.M95320_BASE:#x},8k")
                run_args.append(
                    f"--memory-region={DUAL_BANK_MMIO_BASE:#x},{ctx.dual_mmio_size // 1024}k"
                )
            run_args.append(elf)
            before = elf.read_bytes()
            result = base_verifier.run_command(run_args, timeout=180, env=environment)
            if elf.read_bytes() != before:
                raise VerificationError(f"{rom} map ELF changes during execution")
            records = base_verifier.read_pc_trace(trace)
        except base_verifier.VerificationError as error:
            raise VerificationError(f"{rom} map execution binding: {error}") from error
        return result, records, invokes

    warm_binding = (
        _stock_warm_binding(ctx.target, ctx.composed_image) if ctx.dual_bank_mmio else None
    )

    def coverage(records: Sequence[TraceRecord], invokes: Mapping[int, int]) -> dict[str, int]:
        covered_map = base_verifier.require_payload_coverage(
            records,
            ctx.fixture,
            ctx.map_parsed,
            invokes,
            composed_image=ctx.composed_image,
            adapter_layout=ctx.target.map_layout,
        )
        _require_stock_warm_trace(records, ctx.target, warm_binding)
        return covered_map

    result, records, invokes = execute(ctx.output)
    try:
        covered = coverage(records, invokes)
    except (base_verifier.VerificationError, VerificationError) as error:
        raise VerificationError(f"{rom} map coverage: {error}") from error
    if ctx.marker not in result.stdout:
        raise VerificationError(f"{rom} map lacks its semantic PASS marker")
    negatives = _run_map_negative_omissions(ctx, warm_binding, execute, coverage)
    if ctx.source.read_text(encoding="utf-8") != ctx.source_snapshot:
        raise VerificationError(f"{rom} rendered source changes during execution")
    scope = ",".join(ctx.target.map_layout.assembly_unit_by_key)
    report = f"VQ_SH_ELF_RUNTIME_MAP_COVERAGE status=PASS rom={rom} scope={scope} "
    report += " ".join(f"{key}={value}" for key, value in covered.items())
    return "\n".join((result.stdout.strip(), report, *negatives))
