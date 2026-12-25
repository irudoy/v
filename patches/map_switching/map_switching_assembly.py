"""Static contract checks and payload loader for map-switching SH-2E assembly slices.

Ghidra remains the assembler and round-trip decoder. Shared SH-2E parsing and
machine-byte control-flow auditing live in ``patches.core.assembly``; this
module owns the map-switching ABI, literal, and tracked payload-bundle checks.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from patches import target_symbols  # noqa: E402
from patches.core.assembly import (  # noqa: E402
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
    expand_c_includes,
    expand_includes,
    header_symbols,
    long_literals,
    parse_source,
    parse_source_text,
    strip_comment,
    validate_delay_slots,
    validate_instruction_semantics,
    validate_sh7058s_instruction_subset,
    validate_source_blob,
    word_literals,
)
from patches.core.layout import load_blob_overrides as _load_blob_overrides  # noqa: E402
from patches.core.layout import load_toml_payloads, resolve_unit_source  # noqa: E402
from patches.core.publish import PatchError  # noqa: E402
from patches.map_switching._map_switching_assembly_literals import (  # noqa: E402
    _expected_long_literals,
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

DEFAULT_PAYLOADS = Path(__file__).with_name("map-switching-payloads.toml")
_validate_delay_slots = validate_delay_slots

__all__ = [
    "ALLOWED_REGISTERS",
    "CONTROL_RE",
    "DEFAULT_MANIFEST",
    "DEFAULT_PAYLOADS",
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
    "load_blob_overrides",
    "load_layout",
    "load_payloads",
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


def load_payloads(
    layout: Layout | None = None,
    path: str | Path = DEFAULT_PAYLOADS,
) -> dict[str, bytes]:
    """Read and SHA-validate the tracked raw map-switching machine-code payloads."""
    resolved = layout or load_layout()
    try:
        return load_toml_payloads(resolved, path)
    except ValueError as error:
        raise PatchError(str(error)) from error


def load_blob_overrides(
    layout: Layout,
    arguments: Iterable[tuple[str, str | Path]],
) -> dict[str, bytes]:
    try:
        return _load_blob_overrides(layout, arguments)
    except (OSError, ValueError) as error:
        raise PatchError(str(error)) from error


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
    source_path = resolve_unit_source(source_dir, unit)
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
        validate_sh7058s_instruction_subset(parsed)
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
        unit_literals = long_literals(parsed)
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
