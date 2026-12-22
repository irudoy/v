"""Lock derivation, manifest rendering, and atomic writes for generate_runtime_targets."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

import verify_map_switching

from patches.can_telemetry import (
    can_telemetry_assembly,
    can_telemetry_compose,
    can_telemetry_layout,
    can_telemetry_locks,
)
from patches.launch_control import (
    launch_control_assembly,
    launch_control_compose,
    launch_control_layout,
)
from patches.live_tuning import live_tuning_assembly, live_tuning_compose, live_tuning_layout
from patches.rotational_idle import (
    rotational_idle_assembly,
    rotational_idle_compose,
    rotational_idle_layout,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches.map_switching.map_switching_assembly import ParsedSource
    from patches.runtime_targets import PayloadLocks

TELEMETRY_UPDATE_COMMAND = "tools/sh-elf-run/generate-targets.sh --telemetry --update"


class _SpanLike(Protocol):
    @property
    def start(self) -> int: ...

    @property
    def size(self) -> int: ...


class _AssemblyUnitLike(Protocol):
    @property
    def key(self) -> str: ...

    @property
    def source(self) -> str: ...

    @property
    def span(self) -> _SpanLike: ...

    @property
    def fill(self) -> int: ...


class _AssemblyLayoutLike(Protocol):
    @property
    def assembly_units(self) -> Sequence[_AssemblyUnitLike]: ...

    @property
    def source_text_by_unit(self) -> Mapping[str, str]: ...


class _AssembleFn(Protocol):
    def __call__(
        self,
        layout: _AssemblyLayoutLike,
        parsed_by_unit: Mapping[str, ParsedSource],
        build_dir: Path,
        *,
        canonical: bool = False,
    ) -> dict[str, bytes]: ...


def _block_key(block: str) -> str:
    match = re.match(r'\s*key = "([^"]+)"', block)
    if match is None:
        raise ValueError("assembly_unit block lacks a key declaration")
    return str(match.group(1))


def _assemble(
    layout: _AssemblyLayoutLike,
    parsed_by_unit: Mapping[str, ParsedSource],
    build_dir: Path,
    *,
    canonical: bool = False,
) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    source_texts = layout.source_text_by_unit
    for unit in layout.assembly_units:
        result[unit.key] = verify_map_switching.assemble_unit(
            unit,
            parsed_by_unit[unit.key],
            build_dir,
            source_text=None if canonical else source_texts[unit.key],
        )
    return result


def update_rotational_idle(
    layout: rotational_idle_layout.Layout,
    layout_text: str,
    assemble: _AssembleFn | None = None,
) -> tuple[str, str, list[tuple[str, str, str]]]:
    """Derive Rotational Idle SHA/count locks from assembled units."""
    assemble_fn: _AssembleFn = _assemble if assemble is None else assemble
    rotational_idle_layout.validate_structure(layout)
    unlocked = replace(
        layout,
        assembly_units=tuple(
            replace(u, expected_sha256="0" * 64, instruction_count=0, data_bytes=0)
            for u in layout.assembly_units
        ),
    )
    parsed = rotational_idle_assembly.validate_assembly_sources(unlocked)
    with tempfile.TemporaryDirectory(prefix="vq-ri-payloads-") as directory:
        blobs = assemble_fn(unlocked, parsed, Path(directory), canonical=True)
    units = []
    counts_by_key: dict[str, tuple[int, int]] = {}
    for unit in layout.assembly_units:
        ic = sum(1 for item in parsed[unit.key].statements if item.kind == "instruction")
        db = sum(item.size for item in parsed[unit.key].statements if item.kind != "instruction")
        counts_by_key[unit.key] = (ic, db)
        units.append(
            replace(
                unit,
                expected_sha256=hashlib.sha256(blobs[unit.key]).hexdigest(),
                instruction_count=ic,
                data_bytes=db,
            )
        )
    updated = replace(
        layout,
        assembly_units=tuple(units),
        expected_composition_sha256="0" * 64,
    )
    composition = rotational_idle_compose.compose(layout=updated, blobs=blobs)
    updated = replace(updated, expected_composition_sha256=composition.sha256)
    rotational_idle_compose.compose(layout=updated, blobs=blobs)
    blocks = layout_text.split("[[assembly_unit]]")
    changed: list[tuple[str, str, str]] = []
    for index, raw_block in enumerate(blocks[1:], 1):
        key = _block_key(raw_block)
        old_sha = layout.assembly_unit_by_key[key].expected_sha256
        new_sha = updated.assembly_unit_by_key[key].expected_sha256
        ic, db = counts_by_key[key]
        block = re.sub(
            r'expected_sha256 = "[0-9a-f]{64}"',
            f'expected_sha256 = "{new_sha}"',
            raw_block,
            count=1,
        )
        block = re.sub(
            r"instruction_count = \d+",
            f"instruction_count = {ic}",
            block,
            count=1,
        )
        block = re.sub(
            r"data_bytes = \d+",
            f"data_bytes = {db}",
            block,
            count=1,
        )
        blocks[index] = block
        if old_sha != new_sha:
            changed.append((f"{key}.sha256", old_sha, new_sha))
    rendered = "[[assembly_unit]]".join(blocks)
    rendered = re.sub(
        r'expected_composition_sha256 = "[0-9a-f]{64}"',
        f'expected_composition_sha256 = "{composition.sha256}"',
        rendered,
        count=1,
    )
    if layout.expected_composition_sha256 != composition.sha256:
        changed.append(
            (
                "expected_composition_sha256",
                layout.expected_composition_sha256,
                composition.sha256,
            )
        )
    return rendered, rotational_idle_assembly.render_payloads(updated, blobs), changed


def update_live_tuning(
    layout: live_tuning_layout.Layout,
    layout_text: str,
    assemble: _AssembleFn | None = None,
) -> tuple[str, str, list[tuple[str, str | int | bool, str | int | bool]]]:
    """Derive Live Tuning SHA/count locks from assembled units."""
    assemble_fn: _AssembleFn = _assemble if assemble is None else assemble
    live_tuning_layout.validate_structure(layout)
    unlocked = replace(
        layout,
        payloads_ready=False,
        expected_composition_sha256="0" * 64,
        assembly_units=tuple(
            replace(u, expected_sha256="0" * 64, instruction_count=0, data_bytes=0)
            for u in layout.assembly_units
        ),
    )
    parsed = live_tuning_assembly.validate_assembly_sources(unlocked)
    with tempfile.TemporaryDirectory(prefix="vq-lt-payloads-") as directory:
        blobs = assemble_fn(unlocked, parsed, Path(directory), canonical=True)
    units = []
    counts_by_key: dict[str, tuple[int, int]] = {}
    for unit in layout.assembly_units:
        ic = parsed[unit.key].instruction_count
        db = parsed[unit.key].data_bytes
        counts_by_key[unit.key] = (ic, db)
        units.append(
            replace(
                unit,
                expected_sha256=hashlib.sha256(blobs[unit.key]).hexdigest(),
                instruction_count=ic,
                data_bytes=db,
            )
        )
    provisional = replace(
        layout,
        payloads_ready=False,
        assembly_units=tuple(units),
        expected_composition_sha256="0" * 64,
    )
    composition = live_tuning_compose.compose(layout=provisional, blobs=blobs)
    updated = replace(
        provisional,
        payloads_ready=True,
        expected_composition_sha256=composition.sha256,
    )
    live_tuning_layout.validate_structure(updated)
    live_tuning_assembly.validate_instruction_semantics(updated, parsed, blobs)
    live_tuning_compose.compose(layout=updated, blobs=blobs)
    blocks = layout_text.split("[[assembly_unit]]")
    changed: list[tuple[str, str | int | bool, str | int | bool]] = []
    for index, raw_block in enumerate(blocks[1:], 1):
        key = _block_key(raw_block)
        old_unit = layout.assembly_unit_by_key[key]
        new_unit = updated.assembly_unit_by_key[key]
        ic, db = counts_by_key[key]
        block = re.sub(
            r'expected_sha256 = "[0-9a-f]{64}"',
            f'expected_sha256 = "{new_unit.expected_sha256}"',
            raw_block,
            count=1,
        )
        block = re.sub(
            r"instruction_count = \d+",
            f"instruction_count = {ic}",
            block,
            count=1,
        )
        block = re.sub(
            r"data_bytes = \d+",
            f"data_bytes = {db}",
            block,
            count=1,
        )
        blocks[index] = block
        if old_unit.expected_sha256 != new_unit.expected_sha256:
            changed.append((f"{key}.sha256", old_unit.expected_sha256, new_unit.expected_sha256))
        if old_unit.instruction_count != ic:
            changed.append((f"{key}.instruction_count", old_unit.instruction_count, ic))
        if old_unit.data_bytes != db:
            changed.append((f"{key}.data_bytes", old_unit.data_bytes, db))
    rendered = "[[assembly_unit]]".join(blocks)
    rendered = re.sub(
        r"payloads_ready = (?:true|false)",
        "payloads_ready = true",
        rendered,
        count=1,
    )
    if not layout.payloads_ready:
        changed.append(("payloads_ready", False, True))
    rendered = re.sub(
        r'expected_composition_sha256 = "[0-9a-f]{64}"',
        f'expected_composition_sha256 = "{composition.sha256}"',
        rendered,
        count=1,
    )
    if layout.expected_composition_sha256 != composition.sha256:
        changed.append(
            (
                "expected_composition_sha256",
                layout.expected_composition_sha256,
                composition.sha256,
            )
        )
    return rendered, live_tuning_assembly.render_payloads(updated, blobs), changed


def update_rolling(
    layout: launch_control_layout.Layout,
    layout_text: str,
    assemble: _AssembleFn | None = None,
) -> tuple[str, str, list[tuple[str, str, str]]]:
    """Derive Launch Control locks and require a strict composed-image check."""
    assemble_fn: _AssembleFn = _assemble if assemble is None else assemble
    launch_control_layout.validate_structure(layout)
    parsed = launch_control_assembly.validate_assembly_sources(layout)
    with tempfile.TemporaryDirectory(prefix="vq-launch-payloads-") as directory:
        blobs = assemble_fn(layout, parsed, Path(directory), canonical=True)
    units = tuple(
        replace(unit, expected_sha256=hashlib.sha256(blobs[unit.key]).hexdigest())
        for unit in layout.assembly_units
    )
    updated = replace(layout, assembly_units=units, expected_composition_sha256="0" * 64)
    composition = launch_control_compose.compose(
        layout=updated, blobs=blobs, require_expected_sha256=False
    )
    updated = replace(updated, expected_composition_sha256=composition.sha256)
    launch_control_compose.compose(layout=updated, blobs=blobs)
    blocks = layout_text.split("[[assembly_unit]]")
    changed: list[tuple[str, str, str]] = []
    for index, block in enumerate(blocks[1:], 1):
        key = _block_key(block)
        old = layout.assembly_unit_by_key[key].expected_sha256
        new = updated.assembly_unit_by_key[key].expected_sha256
        blocks[index] = re.sub(
            r'expected_sha256 = "[0-9a-f]{64}"', f'expected_sha256 = "{new}"', block, count=1
        )
        if old != new:
            changed.append((f"{key}.sha256", old, new))
    rendered = "[[assembly_unit]]".join(blocks)
    rendered = re.sub(
        r'expected_composition_sha256 = "[0-9a-f]{64}"',
        f'expected_composition_sha256 = "{composition.sha256}"',
        rendered,
        count=1,
    )
    if layout.expected_composition_sha256 != composition.sha256:
        changed.append(
            ("composition.sha256", layout.expected_composition_sha256, composition.sha256)
        )
    return rendered, launch_control_assembly.render_payloads(updated, blobs), changed


def _derive_telemetry(
    layout: can_telemetry_layout.Layout,
    assemble: _AssembleFn,
) -> tuple[dict[str, ParsedSource], dict[str, bytes], can_telemetry_locks.Locks]:
    """Assemble the telemetry units and derive their locks.

    The unit counts come from the sources, so the full source validation runs
    before the assembled bytes are compared with any lock.
    """
    working = can_telemetry_locks.counted(layout)
    parsed = can_telemetry_assembly.validate_assembly_sources(working)
    with tempfile.TemporaryDirectory(prefix="vq-telemetry-payloads-") as directory:
        blobs = assemble(working, parsed, Path(directory), canonical=True)
    return parsed, blobs, can_telemetry_locks.derive(working, parsed, blobs)


def _checked_telemetry(
    layout: can_telemetry_layout.Layout,
    assemble: _AssembleFn,
) -> str:
    """Return the manifest of ``layout`` when the assembled bytes keep its locks."""
    parsed, blobs, locks = _derive_telemetry(layout, assemble)
    stale = can_telemetry_locks.changes(layout, locks)
    if stale:
        raise can_telemetry_locks.LockError(
            "telemetry locks differ from the assembled payloads: "
            + ", ".join(field for field, _declared, _derived in stale)
            + f"; after an intentional change run {TELEMETRY_UPDATE_COMMAND}"
        )
    can_telemetry_assembly.validate_instruction_semantics(layout, parsed, blobs)
    can_telemetry_compose.compose(layout=layout, blobs=blobs)
    return str(can_telemetry_assembly.render_payloads(layout, blobs))


def update_telemetry(
    layout: can_telemetry_layout.Layout,
    layout_text: str,
    assemble: _AssembleFn | None = None,
) -> tuple[str, str, tuple[tuple[str, object, object], ...]]:
    """Derive the telemetry locks and return the layout text and manifest.

    Returns ``(layout_text, manifest, changes)``. The layout text differs in
    its lock values alone; the reloaded layout then passes the strict path
    that ``--check`` runs.
    """
    assemble_fn: _AssembleFn = _assemble if assemble is None else assemble
    can_telemetry_layout.validate_structure(layout)
    _parsed, _blobs, locks = _derive_telemetry(layout, assemble_fn)
    rendered = can_telemetry_locks.render(
        layout_text, locks, can_telemetry_layout.DEFAULT_MANIFEST.name
    )
    updated = replace(can_telemetry_locks.load_text(rendered), source_texts=layout.source_texts)
    can_telemetry_layout.validate_structure(updated)
    manifest = _checked_telemetry(updated, assemble_fn)
    return (
        str(rendered),
        manifest,
        cast("tuple[tuple[str, object, object], ...]", can_telemetry_locks.changes(layout, locks)),
    )


def _replace_files(contents: Mapping[Path, str]) -> None:
    """Write every changed file to a sibling temporary file, then replace them."""
    staged: list[tuple[Path, Path]] = []
    try:
        for path, content in contents.items():
            encoded = content.encode("utf-8")
            if path.exists() and path.read_bytes() == encoded:
                continue
            descriptor, name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
            )
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
            staged.append((Path(name), path))
        for temporary, path in staged:
            temporary.replace(path)
    finally:
        for temporary, _path in staged:
            temporary.unlink(missing_ok=True)


def _hex_block(data: bytes) -> str:
    value = data.hex()
    return "\n".join(value[index : index + 64] for index in range(0, len(value), 64))


def render(locks: Sequence[PayloadLocks]) -> str:
    lines = [
        "# Generated by make runtime-targets-generate. Do not edit.",
        "# Payloads are independently assembled with GNU SH-2E binutils.",
        "",
        "schema_version = 1",
    ]
    for item in locks:
        lines.extend(
            [
                "",
                f"[target.{item.rom}]",
                f'stock_sha256 = "{item.stock_sha256}"',
                f'map_stage_sha256 = "{item.map_stage_sha256}"',
                f'rolling_stage_sha256 = "{item.rolling_stage_sha256}"',
                f'telemetry_stage_sha256 = "{item.telemetry_stage_sha256}"',
            ]
        )
        for label, payloads in (
            ("map_units", item.map_payloads),
            ("rolling_units", item.rolling_payloads),
            ("telemetry_units", item.telemetry_payloads),
        ):
            lines.extend(["", f"[target.{item.rom}.{label}]"])
            for key, data in payloads.items():
                lines.extend(
                    [
                        f'{key} = """',
                        _hex_block(data),
                        '"""',
                    ]
                )
    return "\n".join(lines) + "\n"
