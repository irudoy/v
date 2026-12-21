#!/usr/bin/env python3
"""Independently assemble and lock Rolling Launch, telemetry, or relocated payloads."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import sys
import tempfile


TOOL_DIR = Path(__file__).resolve().parent
ROOT = TOOL_DIR.parents[1]
for item in (TOOL_DIR, ROOT):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

import verify_eep_kernel
import verify_map_switching

from _generate_runtime_targets_locks import (
    TELEMETRY_UPDATE_COMMAND,
    _assemble,
    _checked_telemetry,
    _derive_telemetry,
    _hex_block,
    _replace_files,
    render,
    update_live_tuning,
    update_rolling,
    update_rotational_idle,
    update_telemetry,
)
from patches import can_telemetry_assembly
from patches import can_telemetry_compose
from patches import can_telemetry_layout
from patches import can_telemetry_locks
from patches import map_switching_assembly
from patches import map_switching_compose
from patches import map_switching_layout
from patches import launch_control_assembly
from patches import launch_control_compose
from patches import launch_control_layout
from patches import live_tuning_assembly
from patches import live_tuning_compose
from patches import live_tuning_layout
from patches import rotational_idle_assembly
from patches import rotational_idle_compose
from patches import rotational_idle_layout
from patches import runtime_targets


def build_eep_kernel():
    """Reconstruct, audit, simulate, and render the SH-2E EEPROM RAM-kernel payload module."""
    return verify_eep_kernel.build_payload_module()


def build_rotational_idle():
    """Reconstruct the canonical Rotational Idle manifest with GNU sh-elf-as."""
    layout = rotational_idle_layout.load_layout()
    rotational_idle_layout.validate_structure(layout)
    parsed = rotational_idle_assembly.validate_assembly_sources(layout)
    with tempfile.TemporaryDirectory(prefix="vq-ri-payloads-") as directory:
        blobs = _assemble(layout, parsed, Path(directory), canonical=True)
    rotational_idle_compose.compose(layout=layout, blobs=blobs)
    return rotational_idle_assembly.render_payloads(layout, blobs)


def build_live_tuning_for_rom(rom: str = "JK08A"):
    """Reconstruct a Live Tuning manifest for ``rom`` with GNU sh-elf-as."""
    layout = live_tuning_layout.load_layout(rom)
    live_tuning_layout.validate_structure(layout)
    parsed = live_tuning_assembly.validate_assembly_sources(layout)
    with tempfile.TemporaryDirectory(prefix=f"vq-lt-{layout.rom.lower()}-payloads-") as directory:
        blobs = _assemble(layout, parsed, Path(directory), canonical=True)
    live_tuning_assembly.validate_instruction_semantics(layout, parsed, blobs)
    live_tuning_compose.compose(layout=layout, blobs=blobs)
    return live_tuning_assembly.render_payloads(layout, blobs)


def build_live_tuning():
    """Reconstruct the canonical JK08A Live Tuning manifest with GNU sh-elf-as."""
    return build_live_tuning_for_rom("JK08A")


def build_live_tuning_1me3b():
    """Reconstruct the exact 1ME3B Live Tuning manifest with GNU sh-elf-as."""
    return build_live_tuning_for_rom("1ME3B")


def build_rolling():
    """Reconstruct the canonical Launch Control manifest with GNU sh-elf-as."""
    layout = launch_control_layout.load_layout()
    launch_control_layout.validate_structure(layout)
    parsed = launch_control_assembly.validate_assembly_sources(layout)
    with tempfile.TemporaryDirectory(prefix="vq-launch-payloads-") as directory:
        blobs = _assemble(layout, parsed, Path(directory), canonical=True)
    launch_control_compose.compose(layout=layout, blobs=blobs)
    return launch_control_assembly.render_payloads(layout, blobs)


def build_telemetry():
    """Reconstruct the canonical manifest with the existing GNU unit assembler."""
    layout = can_telemetry_layout.load_layout()
    can_telemetry_layout.validate_structure(layout)
    return _checked_telemetry(layout, _assemble)


def build_locks(rom):
    # A relocated target carries no Rolling Launch stage; telemetry composes on
    # the map stage only when capabilities.can_telemetry is enabled.
    projected = runtime_targets.project_relocated_target(rom)
    map_switching_layout.validate_structure(projected.map_layout)
    if projected.telemetry_layout is not None:
        can_telemetry_layout.validate_structure(projected.telemetry_layout)
    map_parsed = map_switching_assembly.validate_assembly_sources(projected.map_layout)
    telemetry_parsed = (
        can_telemetry_assembly.validate_assembly_sources(projected.telemetry_layout)
        if projected.telemetry_layout is not None
        else None
    )

    with tempfile.TemporaryDirectory(prefix=f"vq-runtime-target-{rom.lower()}-") as directory:
        build_dir = Path(directory)
        map_payloads = _assemble(projected.map_layout, map_parsed, build_dir)
        telemetry_payloads = (
            _assemble(projected.telemetry_layout, telemetry_parsed, build_dir)
            if projected.telemetry_layout is not None
            else {}
        )

    provisional = runtime_targets.PayloadLocks(
        rom=rom,
        stock_sha256=runtime_targets._sha256(projected.stock_image.data),
        map_stage_sha256=runtime_targets.ZERO_SHA256,
        rolling_stage_sha256=runtime_targets.ZERO_SHA256,
        telemetry_stage_sha256=runtime_targets.ZERO_SHA256,
        map_payloads=map_payloads,
        rolling_payloads={},
        telemetry_payloads=telemetry_payloads,
    )
    target = runtime_targets.project_relocated_target(rom, provisional)
    map_switching_layout.validate_structure(target.map_layout)
    if target.telemetry_layout is not None:
        can_telemetry_layout.validate_structure(target.telemetry_layout)
    map_parsed = map_switching_assembly.validate_assembly_sources(target.map_layout)
    telemetry_parsed = (
        can_telemetry_assembly.validate_assembly_sources(target.telemetry_layout)
        if target.telemetry_layout is not None
        else None
    )
    map_switching_assembly.validate_instruction_semantics(
        target.map_layout, map_parsed, map_payloads
    )
    if target.telemetry_layout is not None:
        can_telemetry_assembly.validate_instruction_semantics(
            target.telemetry_layout, telemetry_parsed, telemetry_payloads
        )

    map_result = map_switching_compose.compose(
        layout=target.map_layout,
        image=target.stock_image,
        blobs=map_payloads,
    )
    if target.telemetry_layout is not None:
        telemetry_layout = replace(
            target.telemetry_layout,
            base_composition_sha256=map_result.sha256,
        )
        telemetry_result = can_telemetry_compose.compose(
            layout=telemetry_layout,
            base=map_result.data,
            blobs=telemetry_payloads,
        )
        telemetry_stage_sha256 = telemetry_result.sha256
    else:
        telemetry_stage_sha256 = map_result.sha256
    return replace(
        provisional,
        map_stage_sha256=map_result.sha256,
        rolling_stage_sha256=map_result.sha256,
        telemetry_stage_sha256=telemetry_stage_sha256,
    )


def _is_native_fn(func):
    return (
        callable(func)
        and getattr(func, "__module__", None) == __name__
        and getattr(func, "__name__", "") != "<lambda>"
    )


def _worker_count(task_count, jobs=None):
    if jobs is not None:
        return max(1, min(task_count, jobs))
    return max(1, min(task_count, os.cpu_count() or 1))


def _run_all_builders(
    roms,
    *,
    jobs=None,
    include_live_tuning=False,
    include_live_tuning_1me3b=False,
):
    task_count = len(roms) + 3 + int(include_live_tuning) + int(include_live_tuning_1me3b)
    workers = _worker_count(task_count, jobs)
    builders = [build_rolling, build_telemetry, build_rotational_idle, build_locks]
    if include_live_tuning:
        builders.append(build_live_tuning)
    if include_live_tuning_1me3b:
        builders.append(build_live_tuning_1me3b)
    if workers > 1 and all(_is_native_fn(fn) for fn in builders):
        with ProcessPoolExecutor(max_workers=workers) as pool:
            rolling_f = pool.submit(build_rolling)
            telemetry_f = pool.submit(build_telemetry)
            rotational_f = pool.submit(build_rotational_idle)
            live_tuning_f = pool.submit(build_live_tuning) if include_live_tuning else None
            live_tuning_1me3b_f = (
                pool.submit(build_live_tuning_1me3b) if include_live_tuning_1me3b else None
            )
            lock_fs = [pool.submit(build_locks, rom) for rom in roms]
            return (
                rolling_f.result(),
                telemetry_f.result(),
                rotational_f.result(),
                live_tuning_f.result() if live_tuning_f is not None else None,
                live_tuning_1me3b_f.result() if live_tuning_1me3b_f is not None else None,
                render([future.result() for future in lock_fs]),
            )
    return (
        build_rolling(),
        build_telemetry(),
        build_rotational_idle(),
        build_live_tuning() if include_live_tuning else None,
        build_live_tuning_1me3b() if include_live_tuning_1me3b else None,
        render([build_locks(rom) for rom in roms]),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="manifest destination (defaults to the selected payload family)",
    )
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--telemetry",
        action="store_true",
        help="reconstruct canonical JK08A telemetry instead of relocated targets",
    )
    parser.add_argument(
        "--rolling",
        action="store_true",
        help="reconstruct canonical JK08A Rolling Launch instead of relocated targets",
    )
    parser.add_argument(
        "--rotational-idle",
        action="store_true",
        help="reconstruct canonical JK08A Rotational Idle instead of relocated targets",
    )
    parser.add_argument(
        "--live-tuning",
        action="store_true",
        help="reconstruct Live Tuning (JK08A and 1ME3B) instead of relocated targets",
    )
    parser.add_argument(
        "--eep-kernel",
        action="store_true",
        help="reconstruct and verify the SH-2E Serial EEPROM 10 FA RAM-kernel payload module",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="reconstruct and check or write every payload family in one container run",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help="maximum worker processes for multi-target builds",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help=(
            "with --telemetry, --rolling, --rotational-idle, or --live-tuning, derive the layout locks from the assembled units "
            "and rewrite them with the manifest"
        ),
    )
    args = parser.parse_args(argv)
    selected_families = sum(
        bool(flag)
        for flag in (
            args.rolling,
            args.telemetry,
            args.rotational_idle,
            args.live_tuning,
            args.eep_kernel,
        )
    )
    if args.all and (selected_families > 0 or args.update or args.output):
        parser.error(
            "--all excludes --rolling, --telemetry, --rotational-idle, --live-tuning, --eep-kernel, --update, and --output"
        )
    if selected_families > 1:
        parser.error(
            "--rolling, --telemetry, --rotational-idle, --live-tuning, and --eep-kernel are mutually exclusive"
        )
    if args.update and (selected_families == 0 or args.eep_kernel or args.check):
        parser.error(
            "--update requires --telemetry, --rolling, --rotational-idle, or --live-tuning and excludes --check"
        )
    if args.all:
        roms = runtime_targets.RELOCATED_ROMS
        include_live_tuning = live_tuning_layout.load_layout().payloads_ready
        include_live_tuning_1me3b = live_tuning_layout.load_layout("1ME3B").payloads_ready
        try:
            (
                rolling_content,
                telemetry_content,
                rotational_content,
                live_tuning_content,
                live_tuning_1me3b_content,
                relocated_content,
            ) = _run_all_builders(
                roms,
                jobs=args.jobs,
                include_live_tuning=include_live_tuning,
                include_live_tuning_1me3b=include_live_tuning_1me3b,
            )
        except can_telemetry_locks.LockError as error:
            parser.error(str(error))
        results = [
            ("family=launch_control", launch_control_assembly.DEFAULT_PAYLOADS, rolling_content),
            ("family=telemetry", can_telemetry_assembly.DEFAULT_PAYLOADS, telemetry_content),
            (
                "family=rotational_idle",
                rotational_idle_assembly.DEFAULT_PAYLOADS,
                rotational_content,
            ),
        ]
        if include_live_tuning:
            results.append(
                ("family=live_tuning", live_tuning_assembly.DEFAULT_PAYLOADS, live_tuning_content)
            )
        if include_live_tuning_1me3b:
            results.append(
                (
                    "family=live_tuning_1me3b",
                    live_tuning_assembly.ME3B_PAYLOADS,
                    live_tuning_1me3b_content,
                )
            )
        results.append(
            (f"targets={len(roms)}", runtime_targets.DEFAULT_PAYLOADS, relocated_content)
        )
        for scope, path, content in results:
            encoded = content.encode("utf-8")
            if args.check:
                try:
                    current = path.read_bytes()
                except OSError as error:
                    parser.error(str(error))
                if current != encoded:
                    parser.error(f"generated payloads differ: {path}")
            else:
                path.write_bytes(encoded)
            print(f"status=PASS output={path} {scope}")
        return 0
    if args.live_tuning and args.output is None:
        lt_targets = (
            (
                "JK08A",
                live_tuning_layout.DEFAULT_MANIFEST,
                live_tuning_assembly.DEFAULT_PAYLOADS,
                build_live_tuning,
                "family=live_tuning",
            ),
            (
                "1ME3B",
                live_tuning_layout.ME3B_MANIFEST,
                live_tuning_assembly.ME3B_PAYLOADS,
                build_live_tuning_1me3b,
                "family=live_tuning_1me3b",
            ),
        )
        if args.update:
            for rom, layout_path, payload_path, _builder, scope in lt_targets:
                try:
                    layout_text, content, changed = update_live_tuning(
                        live_tuning_layout.load_layout(layout_path),
                        layout_path.read_text(encoding="utf-8"),
                    )
                except ValueError as error:
                    parser.error(str(error))
                _replace_files({layout_path: layout_text, payload_path: content})
                for field, declared, derived in changed:
                    print(f"lock {rom}.{field}: {declared} -> {derived}")
                print(
                    f"status=PASS output={payload_path} layout={layout_path} "
                    f"{scope} changed_locks={len(changed)}"
                )
            return 0
        for _rom, _layout_path, payload_path, builder, scope in lt_targets:
            encoded = builder().encode("utf-8")
            if args.check:
                try:
                    current = payload_path.read_bytes()
                except OSError as error:
                    parser.error(str(error))
                if current != encoded:
                    parser.error(f"generated payloads differ: {payload_path}")
            else:
                payload_path.write_bytes(encoded)
            print(f"status=PASS output={payload_path} {scope}")
        return 0
    output = args.output or (
        launch_control_assembly.DEFAULT_PAYLOADS
        if args.rolling
        else can_telemetry_assembly.DEFAULT_PAYLOADS
        if args.telemetry
        else rotational_idle_assembly.DEFAULT_PAYLOADS
        if args.rotational_idle
        else live_tuning_assembly.DEFAULT_PAYLOADS
        if args.live_tuning
        else verify_eep_kernel.PAYLOAD_PY
        if args.eep_kernel
        else runtime_targets.DEFAULT_PAYLOADS
    )
    if args.update:
        if args.rolling:
            layout_module, update, family = launch_control_layout, update_rolling, "launch_control"
        elif args.telemetry:
            layout_module, update, family = can_telemetry_layout, update_telemetry, "telemetry"
        elif args.rotational_idle:
            layout_module, update, family = (
                rotational_idle_layout,
                update_rotational_idle,
                "rotational_idle",
            )
        else:
            layout_module, update, family = live_tuning_layout, update_live_tuning, "live_tuning"
        layout_path = layout_module.DEFAULT_MANIFEST
        try:
            layout_text, content, changed = update(
                layout_module.load_layout(layout_path),
                layout_path.read_text(encoding="utf-8"),
            )
        except ValueError as error:
            parser.error(str(error))
        _replace_files({layout_path: layout_text, output: content})
        for field, declared, derived in changed:
            print(f"lock {field}: {declared} -> {derived}")
        print(
            f"status=PASS output={output} layout={layout_path} "
            f"family={family} changed_locks={len(changed)}"
        )
        return 0
    if args.rolling:
        content = build_rolling()
        scope = "family=rolling"
    elif args.rotational_idle:
        content = build_rotational_idle()
        scope = "family=rotational_idle"
    elif args.live_tuning:
        content = build_live_tuning()
        scope = "family=live_tuning"
    elif args.eep_kernel:
        content = build_eep_kernel()
        scope = "family=eep_kernel"
    elif args.telemetry:
        try:
            content = build_telemetry()
        except can_telemetry_locks.LockError as error:
            parser.error(str(error))
        scope = "family=telemetry"
    else:
        roms = runtime_targets.RELOCATED_ROMS
        workers = _worker_count(len(roms), args.jobs)
        if workers > 1 and _is_native_fn(build_locks):
            with ProcessPoolExecutor(max_workers=workers) as pool:
                locks = list(pool.map(build_locks, roms))
        else:
            locks = [build_locks(rom) for rom in roms]
        content = render(locks)
        scope = f"targets={len(roms)}"
    encoded = content.encode("utf-8")
    if args.check:
        try:
            current = output.read_bytes()
        except OSError as error:
            parser.error(str(error))
        if current != encoded:
            parser.error(f"generated payloads differ: {output}")
        print(f"status=PASS output={output} {scope}")
        return 0
    output.write_bytes(encoded)
    print(f"status=PASS output={output} {scope}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
