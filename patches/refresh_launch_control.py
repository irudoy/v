#!/usr/bin/env python3
"""Derive the Launch Control efficiency table after calibration-editor changes.

The input must carry a valid LCCF v1 Launch Control record. Rewrites the
82-byte efficiency table E[0..40] from stock spark-efficiency table F of the
image and recalculates checksums, then verifies the result with preflash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import apply_map_switching
from patches import build_rom
from patches import calibration_file
from patches import launch_control
from patches import preflash
from patches import rom_checksums
from patches import runtime_targets


class RefreshError(ValueError):
    """The image cannot be normalized without changing independent facts."""


def refresh(source):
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
        data = bytes(rom_checksums.recalculate(data, target.checksum_layout))
        report = preflash.check_image(data, rom)
    except (build_rom.BuildError, preflash.PreflashError, ValueError) as error:
        raise RefreshError(str(error)) from error
    return data, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = calibration_file.require_local_path(args.output)
        if output == args.input.resolve():
            raise RefreshError("input and output paths must differ")
        source = args.input.read_bytes()
        data, report = refresh(source)
        digest = hashlib.sha256(data).hexdigest()
        manifest = dict(
            schema_version=1,
            tool="patches/refresh_launch_control.py",
            rom=report.rom,
            input=str(args.input),
            input_sha256=hashlib.sha256(source).hexdigest(),
            output=str(output),
            output_sha256=digest,
            hardware_status="UNTESTED",
        )
        artifacts = {
            output: data,
            Path(str(output) + ".sha256"): f"{digest} *{output.name}\n".encode(),
            Path(
                str(output) + ".md5"
            ): f"{hashlib.md5(data).hexdigest()} *{output.name}\n".encode(),
            Path(str(output) + ".manifest.json"): (json.dumps(manifest, indent=2) + "\n").encode(),
        }
        apply_map_switching._publish_artifacts(artifacts, output)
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
