"""Derive the Launch Control efficiency table after calibration-editor changes.

The input must carry a valid LCCF v1 Launch Control record. Rewrites the
82-byte efficiency table E[0..40] from stock spark-efficiency table F of the
image and recalculates checksums, then verifies the result with preflash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import build_rom, calibration_file, preflash, rom_checksums, runtime_targets  # noqa: E402
from patches.launch_control import launch_control  # noqa: E402
from patches.map_switching import apply_map_switching  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence


class RefreshError(ValueError):
    """The image cannot be normalized without changing independent facts."""


def refresh(source: bytes | bytearray) -> tuple[bytes, preflash.ImageReport]:
    source = bytes(source)
    try:
        rom, _ = build_rom.select_rom(source)
        target = runtime_targets.load_runtime_target(rom)
        if target.rolling_layout is None:
            raise RefreshError(f"{rom} has no Launch Control configuration")
        span = target.rolling_layout.configuration
        record = source[span.start : span.end]
        calibration = launch_control.Calibration.from_bytes(record)
        if (
            calibration.schema_version != launch_control.CONFIG_SCHEMA_VERSION
            or not calibration.is_valid()
            or calibration.to_bytes() != record
        ):
            raise RefreshError(
                "image carries no valid LCCF v1 Launch Control record; "
                "refresh normalizes current images only"
            )
        data = bytearray(source)
        build_rom.write_efficiency_table(data, target.rolling_layout)
        recalculated = bytes(rom_checksums.recalculate(data, target.checksum_layout))
        report = preflash.check_image(recalculated, rom)
    except (build_rom.BuildError, preflash.PreflashError, ValueError) as error:
        raise RefreshError(str(error)) from error
    return recalculated, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = calibration_file.require_local_path(args.output)
    except (OSError, calibration_file.CalibrationFileError) as error:
        parser.error(str(error))
    if output == args.input.resolve():
        parser.error("input and output paths must differ")
    try:
        source = args.input.read_bytes()
        data, report = refresh(source)
        digest = hashlib.sha256(data).hexdigest()
        manifest = {
            "schema_version": 1,
            "tool": "patches/launch_control/refresh_launch_control.py",
            "rom": report.rom,
            "input": str(args.input),
            "input_sha256": hashlib.sha256(source).hexdigest(),
            "output": str(output),
            "output_sha256": digest,
            "hardware_status": "UNTESTED",
        }
        md5_digest = hashlib.md5(data, usedforsecurity=False).hexdigest()
        artifacts = {
            output: data,
            Path(str(output) + ".sha256"): f"{digest} *{output.name}\n".encode(),
            Path(str(output) + ".md5"): f"{md5_digest} *{output.name}\n".encode(),
            Path(str(output) + ".manifest.json"): (json.dumps(manifest, indent=2) + "\n").encode(),
        }
        apply_map_switching.publish_artifacts(artifacts, output)
    except (
        OSError,
        RefreshError,
        calibration_file.CalibrationFileError,
        apply_map_switching.PatchError,
    ) as error:
        parser.error(str(error))
    print(f"status=PASS rom={report.rom} output={output} sha256={digest} hardware_status=UNTESTED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
