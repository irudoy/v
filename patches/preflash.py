#!/usr/bin/env python3
"""Qualify one built image of one ROM for flashing.

The image qualifies when it is a deterministic rebuild of the registered stock
image of its ROM and the tracked firmware sources are covered by a green CI
``Verify`` run:

- its immutable bytes identify the requested ROM;
- every difference from stock lies inside the calibration ranges, builder
  write sets, or checksum fields, and a rebuild from stock with the extracted
  settings and calibration reproduces the image byte for byte;
- its Launch Control record enables no map while the target layout lacks the
  hold actuator, and its efficiency table matches the image's F table;
- no tracked file under ``FIRMWARE_PATHS`` (``patches/``, ``tools/sh-elf-run/``,
  ``rom-images/``) has uncommitted edits, and a green GitHub Actions ``Verify``
  run covers the latest commit touching those paths (unrelated worktree edits
  in dashboard, KB, or mapkit tools do not block qualification).

Pass ``--image-only`` for the fast offline binary rebuild check alone, or
``--local-gates`` to additionally re-run the ROM patch tests and GNU SH-2E gate
locally. The command prints its results and writes no tracked file.
"""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import apply_calibration
from patches import build_rom
from patches import byte_diff
from patches import can_telemetry
from patches import extract_calibration
from patches import live_tuning
from patches import map_switching_cruise_free
from patches import map_switching_eeprom
from patches import launch_control
from patches import rom_checksums
from patches import rotational_idle
from patches import runtime_targets

WORKFLOW = "Verify"
GATE = ROOT / "tools/sh-elf-run/run.sh"
# Tracked paths whose changes can affect built ROM bytes or firmware gates.
FIRMWARE_PATHS = ("patches/", "tools/sh-elf-run/", "rom-images/")
# Patch tests of the builder, calibration transfer, checksums, runtime
# targets, and CAN telemetry; `--rom` deselects the cases of other ROMs.
TESTS = (
    "patches/tests/test_apply_calibration.py",
    "patches/tests/test_build_rom.py",
    "patches/tests/test_calibration_ranges.py",
    "patches/tests/test_can_telemetry.py",
    "patches/tests/test_extract_calibration.py",
    "patches/tests/test_extract_runtime_states.py",
    "patches/tests/test_live_tuning.py",
    "patches/tests/test_rom_checksums.py",
    "patches/tests/test_rotational_idle.py",
    "patches/tests/test_runtime_endpoints.py",
    "patches/tests/test_runtime_targets.py",
    "patches/tests/test_launch_control.py",
    "patches/tests/test_telemetry_can_ids.py",
)


class PreflashError(Exception):
    """The image or the commit does not qualify for flashing."""


@dataclass(frozen=True)
class ImageReport:
    rom: str
    sha256: str
    stock_sha256: str
    runtime: str
    calibration_bytes: int


def _rebuild(stock, target, extraction):
    calibration = extraction.calibration
    states = dict(calibration.source)
    if states["map_switching"] == extract_calibration.ABSENT:
        data = bytearray(stock)
        for element in calibration.elements:
            data[element.address : element.end] = element.data
        return bytes(rom_checksums.recalculate(data, target.checksum_layout)), "absent"
    valid_telemetry = (
        ("current",)
        if target.telemetry_layout is not None
        else ("current", extract_calibration.ABSENT)
    )
    if states["rolling_launch"] not in ("current", extract_calibration.ABSENT) or (
        states["can_telemetry"] not in valid_telemetry
    ):
        raise PreflashError(
            "image carries a historical runtime endpoint "
            f"(Launch Control {states['rolling_launch']}, CAN telemetry "
            f"{states['can_telemetry']}); rebuild it at HEAD"
        )
    if target.live_tuning_layout is not None and extraction.live_tuning is None:
        raise PreflashError(
            "image carries a historical runtime endpoint (Live Tuning absent); rebuild it at HEAD"
        )
    profile = build_rom.Profile(
        name="image settings",
        rom=target.rom,
        calibration=extraction.rolling or launch_control.Calibration(),
        telemetry=extraction.telemetry or can_telemetry.Configuration(),
        source="image",
        sha256=None,
        map_switching=(extraction.map_switching or map_switching_cruise_free.CruiseFreeConfig()),
        map_switching_eeprom=(
            extraction.map_switching_eeprom or map_switching_eeprom.EepromPersistenceConfig()
        ),
        rotational_idle=(extraction.rotational_idle or rotational_idle.Calibration()),
        live_tuning=(
            extraction.live_tuning or build_rom._default_live_tuning_for_scope(target.rom)
        ),
    )
    try:
        fresh = build_rom.build_image(
            stock, rom=target.rom, profile=profile, source_name=f"{target.rom} stock"
        )
        data = apply_calibration.apply(fresh.data, calibration, source_name="rebuilt image").data
    except (build_rom.BuildError, apply_calibration.ApplicationError) as error:
        raise PreflashError(
            f"image does not rebuild from the {target.rom} stock image: {error}"
        ) from error
    return data, "current"


def require_hold_actuator(target, extraction):
    """Launch Control LCCF v1 always ships with its active spark-cut actuator."""
    layout = target.rolling_layout
    calibration = extraction.rolling
    if layout is None or layout.hold_actuator or calibration is None:
        return
    if calibration.stationary_enable_mask == 0 and calibration.rolling_enable_mask == 0:
        return
    raise PreflashError("Launch Control enables maps, but the target layout has no hold actuator")


def require_trim_efficiency(data, target, extraction):
    """Refuse an efficiency table that differs from F of the image."""
    layout = target.rolling_layout
    if extraction.rolling is None or layout is None:
        return
    try:
        expected = build_rom.efficiency_table(data).to_bytes()
    except build_rom.BuildError as error:
        raise PreflashError(str(error)) from error
    span = layout.efficiency
    if data[span.start : span.end] != expected:
        raise PreflashError(
            "Launch Control trim efficiency table differs from the F table of "
            "the image; run uv run python patches/refresh_launch_control.py "
            "INPUT --output OUTPUT"
        )


def check_image(data, rom):
    """Return the report of an image that rebuilds byte for byte at HEAD."""
    data = bytes(data)
    try:
        detected, _detection = build_rom.select_rom(data)
    except build_rom.BuildError as error:
        raise PreflashError(str(error)) from error
    if detected != rom:
        raise PreflashError(f"image identity is {detected}, not {rom}")
    try:
        extraction = extract_calibration.extract(data, rom=rom, source_name="image")
    except extract_calibration.ExtractionError as error:
        raise PreflashError(
            f"{error}; for editor changes to Launch Control, run "
            "uv run python patches/refresh_launch_control.py INPUT --output OUTPUT"
        ) from error
    if extraction.unexpressed:
        raise PreflashError(
            "image carries runtime settings that the current profile cannot express"
        )
    target = runtime_targets.load_runtime_target(rom)
    require_hold_actuator(target, extraction)
    require_trim_efficiency(data, target, extraction)
    rebuilt, runtime = _rebuild(target.stock_image.data, target, extraction)
    if rebuilt != data:
        offset = byte_diff.first_diff_offset(data, rebuilt)
        raise PreflashError(f"image differs from its rebuild at {offset:#x}")
    return ImageReport(
        rom=rom,
        sha256=hashlib.sha256(data).hexdigest(),
        stock_sha256=extraction.calibration.stock_sha256,
        runtime=runtime,
        calibration_bytes=sum(len(element.data) for element in extraction.calibration.elements),
    )


def _output(command, runner):
    result = runner(command, cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise PreflashError(
            f"{shlex.join(command)} failed: {result.stderr.strip() or result.returncode}"
        )
    return result.stdout


def _is_ancestor(ancestor, descendant, runner):
    result = runner(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def firmware_commit(runner=subprocess.run):
    """Return ``(fw_commit, head)`` when tracked firmware paths are clean."""
    dirty = _output(
        ["git", "status", "--porcelain", "--untracked-files=no", "--", *FIRMWARE_PATHS],
        runner,
    ).strip()
    if dirty:
        raise PreflashError(
            "tracked firmware files differ from HEAD; qualify a committed firmware state"
        )
    head = _output(["git", "rev-parse", "HEAD"], runner).strip()
    fw_commit = _output(
        ["git", "log", "-n", "1", "--format=%H", "--", *FIRMWARE_PATHS],
        runner,
    ).strip()
    return (fw_commit or head), head


def _first_green(runs):
    for run in runs:
        if run.get("status") == "completed" and run.get("conclusion") == "success":
            return run
    return None


def green_run(commit, runner=subprocess.run, *, head=None):
    """Return a green ``Verify`` run covering ``commit`` (up to ``head``)."""
    target = head or commit
    runs = json.loads(
        _output(
            [
                "gh",
                "run",
                "list",
                "--workflow",
                WORKFLOW,
                "--commit",
                target,
                "--json",
                "databaseId,status,conclusion,url,headSha",
                "--limit",
                "20",
            ],
            runner,
        )
    )
    matched = _first_green(runs)
    if matched is not None:
        return matched

    if head and head != commit:
        candidates = json.loads(
            _output(
                [
                    "gh",
                    "run",
                    "list",
                    "--workflow",
                    WORKFLOW,
                    "--status",
                    "success",
                    "--json",
                    "databaseId,status,conclusion,url,headSha",
                    "--limit",
                    "30",
                ],
                runner,
            )
        )
        for run in candidates:
            sha = run.get("headSha")
            if (
                run.get("status") == "completed"
                and run.get("conclusion") == "success"
                and isinstance(sha, str)
                and sha
                and (sha == commit or _is_ancestor(commit, sha, runner))
                and (sha == head or _is_ancestor(sha, head, runner))
            ):
                return run

    if not runs:
        raise PreflashError(f"firmware commit {commit} has no green {WORKFLOW} run")
    for run in runs:
        if run["status"] != "completed":
            raise PreflashError(
                f"the {WORKFLOW} run of commit {target} has not finished: {run['url']}"
            )
    run = runs[0]
    raise PreflashError(
        f"the {WORKFLOW} run of commit {target} concluded {run['conclusion']}: {run['url']}"
    )


def qualify_firmware_ci(runner=subprocess.run):
    """Return ``(fw_commit, run)`` when firmware paths are clean and CI-verified."""
    fw_commit, head = firmware_commit(runner)
    run = green_run(fw_commit, runner, head=head)
    return fw_commit, run


def _execute(command, runner, failure):
    print("preflash: " + shlex.join(command), flush=True)
    if runner(command, cwd=ROOT, check=False).returncode != 0:
        raise PreflashError(failure)


def run_tests(rom, pytest, runner=subprocess.run):
    _execute([*pytest, "-q", "--rom", rom, *TESTS], runner, f"the patch tests of {rom} failed")


def run_gate(rom, runner=subprocess.run):
    _execute([str(GATE), "--rom", rom], runner, f"the GNU SH-2E gate of {rom} failed")


def main(argv=None, runner=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", type=Path, help="built image to qualify")
    parser.add_argument("--rom", required=True, choices=runtime_targets.SUPPORTED_ROMS)
    parser.add_argument(
        "--image-only",
        action="store_true",
        help="run the offline binary rebuild check only (skip git and CI lookup)",
    )
    parser.add_argument(
        "--local-gates",
        action="store_true",
        help="also re-run ROM patch tests and the local GNU SH-2E gate",
    )
    parser.add_argument(
        "--pytest", default="uv run pytest", help="pytest command (default: %(default)s)"
    )
    args = parser.parse_args(argv)
    try:
        try:
            data = args.image.read_bytes()
        except OSError as error:
            raise PreflashError(f"cannot read {args.image}: {error}") from error
        report = check_image(data, args.rom)
        print(
            f"preflash: image rom={report.rom} sha256={report.sha256} "
            f"stock_sha256={report.stock_sha256} runtime={report.runtime} "
            f"calibration_bytes={report.calibration_bytes}",
            flush=True,
        )
        if args.image_only:
            print(
                f"PREFLASH status=PASS rom={report.rom} image_sha256={report.sha256} "
                f"stock_sha256={report.stock_sha256} mode=image-only"
            )
            return 0
        commit, run = qualify_firmware_ci(runner)
        ci_commit = run.get("headSha") or commit
        print(
            f"preflash: firmware_commit={commit} verified_commit={ci_commit} "
            f"{WORKFLOW} {run['url']}",
            flush=True,
        )
        if args.local_gates:
            run_tests(args.rom, shlex.split(args.pytest), runner)
            run_gate(args.rom, runner)
    except PreflashError as error:
        print(f"PREFLASH status=REFUSE rom={args.rom} reason={error}", file=sys.stderr)
        return 1
    print(
        f"PREFLASH status=PASS rom={report.rom} image_sha256={report.sha256} "
        f"stock_sha256={report.stock_sha256} commit={commit} ci_run={run['url']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
