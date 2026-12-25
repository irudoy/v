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
- no tracked file under ``FIRMWARE_PATHS`` (``patches/``, ``tools/romcore/``,
  ``tools/protocols/``, ``tools/sh-elf-run/``, ``rom-images/``) has uncommitted
  edits, and a green GitHub Actions ``Verify`` run covers the latest commit
  touching those paths (unrelated worktree edits in dashboard, KB, or mapkit
  tools do not block qualification).

Pass ``--image-only`` for the fast offline binary rebuild check alone, or
``--local-gates`` to additionally re-run the ROM patch tests and GNU SH-2E gate
locally. The command prints its results and writes no tracked file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

ROOT = Path(__file__).resolve().parents[1]
ROMCORE_SRC = ROOT / "tools" / "romcore" / "src"
for _path in (str(ROMCORE_SRC), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from romcore import rom_checksums  # noqa: E402

from patches import (  # noqa: E402
    apply_calibration,
    build_rom,
    byte_diff,
    extract_calibration,
    runtime_targets,
)
from patches.can_telemetry import can_telemetry  # noqa: E402
from patches.launch_control import launch_control  # noqa: E402
from patches.map_switching import map_switching_cruise_free, map_switching_eeprom  # noqa: E402
from patches.rotational_idle import rotational_idle  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

WORKFLOW = "Verify"
GATE = ROOT / "tools/sh-elf-run/run.sh"
# Tracked paths whose changes can affect built ROM bytes or firmware gates.
FIRMWARE_PATHS = (
    "patches/",
    "defs/telemetry/",
    "defs/rom-supersessions.toml",
    "defs/registries/vq37-native-fuel-cut.toml",
    "tools/romcore/",
    "tools/protocols/",
    "tools/rom_supersessions.py",
    "tools/sh-elf-run/",
    "rom-images/",
)
# Patch tests of the builder, calibration transfer, checksums, runtime
# targets, and CAN telemetry; `--rom` deselects the cases of other ROMs.
TESTS = (
    "patches/tests/core/test_apply_calibration.py",
    "patches/tests/core/test_build_rom.py",
    "patches/tests/core/test_calibration_ranges.py",
    "patches/tests/can_telemetry/test_can_telemetry.py",
    "patches/tests/core/test_extract_calibration.py",
    "patches/tests/core/test_extract_runtime_states.py",
    "patches/tests/live_tuning/test_live_tuning.py",
    "patches/tests/live_tuning/test_live_tuning_1me3b.py",
    "patches/tests/live_tuning/test_live_tuning_protocol.py",
    "patches/tests/core/test_rom_checksums.py",
    "patches/tests/rotational_idle/test_rotational_idle.py",
    "patches/tests/core/test_runtime_endpoints.py",
    "patches/tests/core/test_runtime_targets.py",
    "patches/tests/launch_control/test_launch_control.py",
    "patches/tests/can_telemetry/test_telemetry_can_ids.py",
)


class _CommandResult(Protocol):
    @property
    def returncode(self) -> int: ...

    @property
    def stdout(self) -> str | bytes | None: ...

    @property
    def stderr(self) -> str | bytes | None: ...


class CommandRunner(Protocol):
    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path = ...,
        capture_output: bool = ...,
        text: bool = ...,
        check: bool = ...,
    ) -> _CommandResult: ...


class PreflashError(Exception):
    """The image or the commit does not qualify for flashing."""


@dataclass(frozen=True)
class ImageReport:
    rom: str
    sha256: str
    stock_sha256: str
    runtime: str
    calibration_bytes: int


def _rebuild(
    stock: bytes,
    target: runtime_targets.RuntimeTarget,
    extraction: extract_calibration.Extraction,
) -> tuple[bytes, str]:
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
        live_tuning=(extraction.live_tuning or build_rom.default_live_tuning_for_scope(target.rom)),
    )
    try:
        fresh = build_rom.build_image(
            stock, rom=target.rom, profile=profile, source_name=f"{target.rom} stock"
        )
        rebuilt = apply_calibration.apply(fresh.data, calibration, source_name="rebuilt image").data
    except (build_rom.BuildError, apply_calibration.ApplicationError) as error:
        raise PreflashError(
            f"image does not rebuild from the {target.rom} stock image: {error}"
        ) from error
    return rebuilt, "current"


def rebuild_image(
    stock: bytes,
    target: runtime_targets.RuntimeTarget,
    extraction: extract_calibration.Extraction,
) -> tuple[bytes, str]:
    """Rebuild an image from stock and extracted calibration/settings."""
    return _rebuild(stock, target, extraction)


def require_hold_actuator(
    target: runtime_targets.RuntimeTarget,
    extraction: extract_calibration.Extraction,
) -> None:
    """Launch Control LCCF v1 always ships with its active spark-cut actuator."""
    layout = target.launch_control_layout
    calibration = extraction.rolling
    if layout is None or layout.hold_actuator or calibration is None:
        return
    if calibration.stationary_enable_mask == 0 and calibration.rolling_enable_mask == 0:
        return
    raise PreflashError("Launch Control enables maps, but the target layout has no hold actuator")


def require_trim_efficiency(
    data: bytes,
    target: runtime_targets.RuntimeTarget,
    extraction: extract_calibration.Extraction,
) -> None:
    """Refuse an efficiency table that differs from F of the image."""
    layout = target.launch_control_layout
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
            "the image; run uv run python patches/build_rom.py INPUT "
            "--refresh-launch-control --output OUTPUT"
        )


def check_image(data: bytes | bytearray, rom: str) -> ImageReport:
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
            "uv run python patches/build_rom.py INPUT --refresh-launch-control --output OUTPUT"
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
        detail = f" at {offset:#x}" if offset is not None else ""
        raise PreflashError(f"image differs from its rebuild{detail}")
    return ImageReport(
        rom=rom,
        sha256=hashlib.sha256(data).hexdigest(),
        stock_sha256=extraction.calibration.stock_sha256,
        runtime=runtime,
        calibration_bytes=sum(len(element.data) for element in extraction.calibration.elements),
    )


def _output(command: Sequence[str], runner: CommandRunner) -> str:
    result = runner(command, cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        stderr_text = result.stderr.strip() if isinstance(result.stderr, str) else ""
        raise PreflashError(f"{shlex.join(command)} failed: {stderr_text or result.returncode}")
    return result.stdout if isinstance(result.stdout, str) else ""


def _is_ancestor(ancestor: str, descendant: str, runner: CommandRunner) -> bool:
    result = runner(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def firmware_commit(runner: CommandRunner = subprocess.run) -> tuple[str, str]:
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


def _first_green(runs: list[dict[str, object]]) -> dict[str, object] | None:
    for run in runs:
        if (
            run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and run.get("event") != "pull_request"
        ):
            return run
    return None


def _parse_run_list(raw_json: str) -> list[dict[str, object]]:
    parsed = json.loads(raw_json)
    if not isinstance(parsed, list):
        raise PreflashError("unexpected gh run list output")
    runs: list[dict[str, object]] = []
    for item in parsed:
        if isinstance(item, dict):
            entry: dict[str, object] = {
                key: value for key, value in item.items() if isinstance(key, str)
            }
            runs.append(entry)
    return runs


def green_run(
    commit: str,
    runner: CommandRunner = subprocess.run,
    *,
    head: str | None = None,
) -> dict[str, object]:
    """Return a green ``Verify`` run covering ``commit`` (up to ``head``)."""
    target = head or commit
    runs = [
        run
        for run in _parse_run_list(
            _output(
                [
                    "gh",
                    "run",
                    "list",
                    "--workflow",
                    WORKFLOW,
                    "--branch",
                    "master",
                    "--commit",
                    target,
                    "--json",
                    "databaseId,status,conclusion,url,headSha,event",
                    "--limit",
                    "20",
                ],
                runner,
            )
        )
        if run.get("event") != "pull_request"
    ]
    matched = _first_green(runs)
    if matched is not None:
        return matched

    if head is not None and head not in {"", commit}:
        candidates = _parse_run_list(
            _output(
                [
                    "gh",
                    "run",
                    "list",
                    "--workflow",
                    WORKFLOW,
                    "--branch",
                    "master",
                    "--status",
                    "success",
                    "--json",
                    "databaseId,status,conclusion,url,headSha,event",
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
                and run.get("event") != "pull_request"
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


def qualify_firmware_ci(
    runner: CommandRunner = subprocess.run,
) -> tuple[str, dict[str, object]]:
    """Return ``(fw_commit, run)`` when firmware paths are clean and CI-verified."""
    fw_commit, head = firmware_commit(runner)
    run = green_run(fw_commit, runner, head=head)
    return fw_commit, run


def _execute(command: Sequence[str], runner: CommandRunner, failure: str) -> None:
    print("preflash: " + shlex.join(command), flush=True)
    if runner(command, cwd=ROOT, check=False).returncode != 0:
        raise PreflashError(failure)


def run_tests(
    rom: str,
    pytest: Sequence[str],
    runner: CommandRunner = subprocess.run,
) -> None:
    _execute([*pytest, "-q", "--rom", rom, *TESTS], runner, f"the patch tests of {rom} failed")


def run_gate(rom: str, runner: CommandRunner = subprocess.run) -> None:
    _execute([str(GATE), "--rom", rom], runner, f"the GNU SH-2E gate of {rom} failed")


def main(
    argv: Sequence[str] | None = None,
    runner: CommandRunner = subprocess.run,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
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
