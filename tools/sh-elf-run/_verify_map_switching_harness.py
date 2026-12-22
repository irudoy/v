"""Harness execution helpers and ELF symbol binding for verify_map_switching."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from _verify_map_switching_consumers import NM, OBJCOPY, VerificationError
from elf_storage_layout import require_separate_storage

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from pathlib import Path
    from subprocess import CompletedProcess

    from _verify_map_switching_consumers import _RunCommandFn

    from patches.map_switching import map_switching_assembly as assembly_model
    from patches.map_switching import map_switching_compose as composer
    from patches.map_switching import map_switching_layout as layout_model


@dataclass(frozen=True)
class NativeFixtureSummary:
    layout: layout_model.Layout
    audit: assembly_model.InstructionAudit
    composition: composer.Composition
    relocated: int
    differentiated: int
    stubs: int
    dynamic_marker: str


@dataclass(frozen=True)
class NativeStageResults:
    launch: dict[str, int]
    telemetry: dict[str, int]
    rotational_idle: dict[str, int]
    live_tuning: dict[str, int]


@dataclass(frozen=True)
class NegativeOmissionContext:
    fixture: bytes | bytearray
    composed_image: bytes | bytearray
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource]
    layout: layout_model.Layout
    build_dir: Path
    marker: str
    storage_regions: Sequence[tuple[int, int]]
    run_cmd: _RunCommandFn
    require_coverage: Callable[
        [Sequence[tuple[int, int, int]], Mapping[int, int]],
        dict[str, int],
    ]


def read_elf_section(
    path: Path,
    name: str,
    build_dir: Path,
    *,
    run_cmd: _RunCommandFn,
) -> bytes:
    output = build_dir / f"{path.stem}-{name}.raw"
    run_cmd([OBJCOPY, "-O", "binary", "--only-section", f".{name}", path, output])
    return output.read_bytes()


def read_invoke_symbols(
    path: Path,
    names: Collection[str],
    *,
    run_cmd: _RunCommandFn,
) -> dict[str, tuple[int, int]]:
    found: dict[str, tuple[int, int]] = {}
    for line in run_cmd([NM, "-S", "--defined-only", path]).stdout.splitlines():
        match = re.fullmatch(r"([0-9a-f]+)\s+([0-9a-f]+)\s+\w\s+(\S+)", line)
        if match and match.group(3) in names:
            found[match.group(3)] = (int(match.group(1), 16), int(match.group(2), 16))
    if set(found) != set(names):
        raise VerificationError("ELF lacks exact invoke function extents")
    return found


def invoke_trace_bindings(  # noqa: PLR0913
    elf: Path,
    invoke: Path,
    fixture: bytes | bytearray,
    build_dir: Path,
    *,
    names: Collection[str],
    run_cmd: _RunCommandFn,
    read_text_vma: Callable[[Path], int],
) -> tuple[list[tuple[int, int]], dict[int, int]]:
    """Bind the final ELF ROM and the named invoke functions to independently built bytes."""
    if read_elf_section(elf, "rom", build_dir, run_cmd=run_cmd) != fixture:
        raise VerificationError("final ELF ROM differs from the verified simulator fixture")
    text = read_elf_section(elf, "text", build_dir, run_cmd=run_cmd)
    original = read_elf_section(invoke, "text", build_dir, run_cmd=run_cmd)
    text_vma = read_text_vma(elf)
    linked = read_invoke_symbols(elf, names, run_cmd=run_cmd)
    assembled = read_invoke_symbols(invoke, names, run_cmd=run_cmd)
    ranges: list[tuple[int, int]] = []
    words: dict[int, int] = {}
    for name, (address, size) in linked.items():
        origin, expected_size = assembled[name]
        linked_bytes = text[address - text_vma : address - text_vma + size]
        if (
            not size
            or size % 2
            or size != expected_size
            or linked_bytes != original[origin : origin + size]
        ):
            raise VerificationError(f"linked invoke instructions differ: {name}")
        ranges.append((address, address + size))
        words.update(
            (address + offset, int.from_bytes(linked_bytes[offset : offset + 2], "big"))
            for offset in range(0, size, 2)
        )
    return ranges, words


def require_map_harness_markers(stdout: str, marker: str) -> None:
    if marker not in stdout:
        raise VerificationError(
            "dynamic harness returned zero without the semantic PASS marker"
            + (f"\n{stdout.rstrip()}" if stdout else "")
        )
    for pattern, label in (
        (
            r"^VQ_SH_ELF_MAP_SWITCHING_FUEL_CUT status=PASS cases=[1-9][0-9]* entries=1$",
            "fuel-cut consumer completion marker is missing",
        ),
        (
            r"^VQ_SH_ELF_MAP_SWITCHING_THROTTLE_SCALAR status=PASS cases=[1-9][0-9]* entries=1$",
            "throttle scalar completion marker is missing",
        ),
        (
            r"^VQ_SH_ELF_MAP_SWITCHING_THROTTLE_CLUSTER status=PASS cases=[1-9][0-9]* entries=1$",
            "throttle-cluster prefix completion marker is missing",
        ),
    ):
        if not re.search(pattern, stdout, re.MULTILINE):
            raise VerificationError(label)


def map_harness_omissions(
    layout: layout_model.Layout,
    parsed_by_unit: Mapping[str, assembly_model.ParsedSource],
) -> tuple[tuple[str, str, str, str], ...]:
    adapter_entry = layout.code_region_by_key["adapter_select_helper"].entry
    selector_entry = parsed_by_unit["selector_host"].labels["selector_host"]
    feedback_entry = parsed_by_unit["cruise_feedback_wrapper"].labels["cruise_feedback_wrapper"]
    cruise_entry = parsed_by_unit["cruise_free_selector"].labels["stationary_rx_wrapper"]
    eeprom_entry = parsed_by_unit["eeprom_persistence"].labels["eeprom_task_wrapper"]
    return (
        (
            "limiter",
            "if (!run_limiter_cases())",
            "uncovered entry 0x000d22a0",
            "VQ_SH_ELF_PAYLOAD_COVERAGE_NEGATIVE",
        ),
        (
            "adapters",
            "if (!run_adapter_cases())",
            f"uncovered entry {adapter_entry:#010x}",
            "VQ_SH_ELF_ADAPTER_COVERAGE_NEGATIVE",
        ),
        (
            "selector",
            "if (!run_selector_cases())",
            f"uncovered entry {selector_entry:#010x}",
            "VQ_SH_ELF_SELECTOR_COVERAGE_NEGATIVE",
        ),
        (
            "feedback",
            "if (!run_feedback_cases(&feedback_invocations))",
            f"uncovered entry {feedback_entry:#010x}",
            "VQ_SH_ELF_FEEDBACK_COVERAGE_NEGATIVE",
        ),
        (
            "cruise_free",
            "if (!run_cruise_free_cases())",
            f"uncovered entry {cruise_entry:#010x}",
            "VQ_SH_ELF_CRUISE_FREE_COVERAGE_NEGATIVE",
        ),
        (
            "eeprom",
            "if (!run_eeprom_cases())",
            f"uncovered entry {eeprom_entry:#010x}",
            "VQ_SH_ELF_EEPROM_COVERAGE_NEGATIVE",
        ),
    )


def run_negative_omissions(
    source: str,
    positive_source: Path,
    command: Sequence[str | Path],
    execute_fn: Callable[
        [Path], tuple[CompletedProcess[str], list[tuple[int, int, int]], dict[int, int]]
    ],
    context: NegativeOmissionContext,
) -> tuple[list[str], list[tuple[Path, str]]]:
    negative_markers: list[str] = []
    negative_sources: list[tuple[Path, str]] = []
    for name, call, expected_reason, prefix in map_harness_omissions(
        context.layout, context.parsed_by_unit
    ):
        if source.count(call) != 1:
            raise VerificationError(f"negative harness lacks its unique {name}-case call")
        negative_source = context.build_dir / f"map-switching-no-{name}-cases.c"
        negative_text = source.replace(call, call.replace("if (", "if (0 && ", 1))
        negative_source.write_text(negative_text, encoding="utf-8")
        negative_sources.append((negative_source, negative_text))
        negative_elf = context.build_dir / f"map-switching-no-{name}-cases.elf"
        negative_command = list(command)
        negative_command[negative_command.index("-o") + 1] = negative_elf
        negative_command[negative_command.index(positive_source)] = negative_source
        context.run_cmd(negative_command, timeout=120)
        require_separate_storage(negative_elf, context.storage_regions)
        negative, records, invoke_words = execute_fn(negative_elf)
        if context.marker not in negative.stdout:
            raise VerificationError(
                "negative harness does not preserve the existing semantic PASS marker"
            )
        try:
            context.require_coverage(records, invoke_words)
        except VerificationError as error:
            if str(error) != expected_reason:
                raise VerificationError(
                    f"negative harness fails outside its omitted entry: {error}"
                ) from error
        else:
            raise VerificationError(f"PC coverage accepts the omitted {name} cases")
        if negative_source.read_text(encoding="utf-8") != negative_text:
            raise VerificationError("negative harness source changes during verification")
        negative_markers.append(f"{prefix} status=PASS {expected_reason}")
    return negative_markers, negative_sources
