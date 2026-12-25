"""Apply a local calibration file over a fresh stock build.

The input must be byte-identical to a build of the registered stock image of
the calibration file with the settings that its configuration records hold;
the command rebuilds that image in memory and compares every byte. Each
configuration record that the calibration file binds must hold the extracted
settings unless ``--replace-settings`` explicitly replaces them, so a transfer
cannot fall back to the built-in profile unnoticed. The command writes the
calibration elements, derives the Rolling Launch efficiency table from the
resulting F table, and recalculates every checksum. It requires every difference
from the build to lie in calibration ranges, the derived efficiency table or
checksum fields, and the output to remain a valid extraction input.

One successful run creates the ROM and its SHA-256, MD5, and JSON manifest
sidecars without overwriting existing files. Outputs must lie outside the
repository or in a path that Git ignores.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_checksums  # noqa: E402

from patches import (  # noqa: E402
    build_rom,
    byte_diff,
    calibration_file,
    calibration_ranges,
    extract_calibration,
    runtime_targets,
)
from patches.can_telemetry import can_telemetry  # noqa: E402
from patches.core import publish  # noqa: E402
from patches.launch_control import launch_control  # noqa: E402
from patches.live_tuning import live_tuning  # noqa: E402
from patches.map_switching import (  # noqa: E402
    map_switching_cruise_free,
    map_switching_eeprom,
)
from patches.rotational_idle import rotational_idle  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

MANIFEST_SCHEMA_VERSION = 1
TOOL_NAME = "patches/apply_calibration.py"


class ApplicationError(ValueError):
    """Raised when a calibration cannot be applied to an input image."""


@dataclass(frozen=True)
class Application:
    data: bytes
    rom: str
    calibration: calibration_file.CalibrationFile
    settings: tuple[tuple[str, str], ...]
    input_sha256: str
    input_checksums: dict[str, int]
    output_checksums: dict[str, int]
    changed_bytes: int
    checksum_changed_bytes: int


def sha256(data: bytes | bytearray) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def md5(data: bytes | bytearray) -> str:
    return hashlib.md5(bytes(data), usedforsecurity=False).hexdigest()


def _records(target: runtime_targets.RuntimeTarget, data: bytes) -> dict[str, bytes]:
    records: dict[str, bytes] = {}
    if target.telemetry_layout is not None:
        telemetry = target.telemetry_layout.configuration
        records["can_telemetry"] = bytes(data[telemetry.start : telemetry.end])
    if target.launch_control_layout is not None:
        rolling = target.launch_control_layout.configuration
        records["rolling_launch"] = bytes(data[rolling.start : rolling.end])
    if target.map_layout.cruise_free is not None:
        cf = target.map_layout.cruise_free.config
        records["map_switching"] = bytes(data[cf.start : cf.end])
    if target.map_layout.eeprom_persistence is not None:
        ee = target.map_layout.eeprom_persistence.config
        records["map_switching_eeprom"] = bytes(data[ee.start : ee.end])
    if target.rotational_idle_layout is not None:
        ri = target.rotational_idle_layout.configuration
        records["rotational_idle"] = bytes(data[ri.start : ri.end])
    if target.live_tuning_layout is not None:
        lt = target.live_tuning_layout.configuration
        records["live_tuning"] = bytes(data[lt.start : lt.end])
    return records


def _decode_live_tuning_record(rom: str, raw: bytes) -> live_tuning.LiveTuningConfig:
    cfg = live_tuning.require_structural_config_for_rom(rom, live_tuning.decode_config(raw))
    if live_tuning.encode_config(cfg) != raw:
        raise ValueError("Live Tuning configuration record does not round trip")
    return cfg


def _require_fresh_build(
    source: bytes,
    target: runtime_targets.RuntimeTarget,
    rom: str,
    source_name: str,
) -> dict[str, bytes]:
    """Rebuild the stock image with the settings of ``source`` and require
    the same bytes."""
    records = _records(target, source)
    try:
        calibration = (
            launch_control.Calibration.from_bytes(records["rolling_launch"])
            if "rolling_launch" in records
            else launch_control.Calibration()
        )
        telemetry = (
            can_telemetry.Configuration.from_bytes(records["can_telemetry"])
            if "can_telemetry" in records
            else can_telemetry.Configuration()
        )
        map_switching_cfg = (
            map_switching_cruise_free.CruiseFreeConfig.from_bytes(records["map_switching"])
            if "map_switching" in records
            else map_switching_cruise_free.CruiseFreeConfig()
        )
        map_switching_ee_cfg = (
            map_switching_eeprom.EepromPersistenceConfig.from_bytes(records["map_switching_eeprom"])
            if "map_switching_eeprom" in records
            else map_switching_eeprom.EepromPersistenceConfig()
        )
        rotational_idle_cfg = (
            rotational_idle.Calibration.from_bytes(records["rotational_idle"])
            if "rotational_idle" in records
            else rotational_idle.Calibration()
        )
        live_tuning_cfg = (
            _decode_live_tuning_record(rom, records["live_tuning"])
            if "live_tuning" in records
            else build_rom.default_live_tuning_for_scope(rom)
        )
    except (TypeError, ValueError) as error:
        raise ApplicationError(
            f"{source_name}: is not a fresh build of the {rom} stock image: {error}"
        ) from error
    if (
        not calibration.is_valid()
        or not telemetry.is_valid()
        or not map_switching_cfg.is_valid()
        or not map_switching_ee_cfg.is_valid()
        or not rotational_idle_cfg.is_valid()
    ):
        raise ApplicationError(
            f"{source_name}: is not a fresh build of the {rom} stock image: "
            "its configuration records are not current settings"
        )
    profile = build_rom.Profile(
        name="input settings",
        rom=rom,
        calibration=calibration,
        telemetry=telemetry,
        source=source_name,
        sha256=None,
        map_switching=map_switching_cfg,
        map_switching_eeprom=map_switching_ee_cfg,
        rotational_idle=rotational_idle_cfg,
        live_tuning=live_tuning_cfg,
    )
    try:
        fresh = build_rom.build_image(
            target.stock_image.data,
            rom=rom,
            profile=profile,
            source_name=f"{rom} stock",
        ).data
    except build_rom.BuildError as error:
        raise ApplicationError(
            f"{source_name}: is not a fresh build of the {rom} stock image: {error}"
        ) from error
    if fresh != source:
        differences = byte_diff.diff_offsets_sorted(source, fresh)
        checksum_offsets = rom_checksums.checksum_byte_offsets(target.checksum_layout)
        # Checksum fields only follow the edit that made the difference.
        first = next(
            (offset for offset in differences if offset not in checksum_offsets),
            differences[0],
        )
        raise ApplicationError(
            f"{source_name}: is not a fresh build of the {rom} stock image; "
            f"first difference at {first:#x}"
        )
    return records


def _require_misfire_calibration(target: runtime_targets.RuntimeTarget, data: bytes) -> None:
    """Refuse a misfire-latch calibration equal to the spark-cut marker."""
    layout = target.launch_control_layout
    if (
        layout is not None
        and layout.hold_actuator
        and data[launch_control.MISFIRE_CALIBRATION_ADDRESS] == launch_control.MISFIRE_MARKER
    ):
        raise ApplicationError(
            f"calibration byte {launch_control.MISFIRE_CALIBRATION_ADDRESS:#x} "
            f"equals the Launch Control misfire marker "
            f"{launch_control.MISFIRE_MARKER:#04x}"
        )


def _match_settings(
    calibration: calibration_file.CalibrationFile,
    records: dict[str, bytes],
    *,
    replace_settings: bool,
    source_name: str,
) -> tuple[tuple[str, str], ...]:
    settings: list[tuple[str, str]] = []
    differing: list[str] = []
    for component, digest in calibration.settings:
        if component not in records:
            differing.append(component)
            settings.append((component, "replaced"))
        elif sha256(records[component]) == digest:
            settings.append((component, "matched"))
        else:
            differing.append(component)
            settings.append((component, "replaced"))
    if differing and not replace_settings:
        raise ApplicationError(
            f"{source_name}: build settings differ from the extracted "
            f"settings: {', '.join(differing)}; build with the extracted "
            "profile or pass --replace-settings to replace them"
        )
    return tuple(settings)


def _apply_and_recalculate(
    source: bytes,
    target: runtime_targets.RuntimeTarget,
    calibration: calibration_file.CalibrationFile,
) -> tuple[bytes, rom_checksums.ChecksumValues, frozenset[int]]:
    buf = bytearray(source)
    for element in calibration.elements:
        buf[element.address : element.end] = element.data
    efficiency_offsets: frozenset[int] = frozenset()
    if target.launch_control_layout is not None:
        # The transferred F table derives the efficiency table.
        try:
            efficiency_offsets = build_rom.write_efficiency_table(buf, target.launch_control_layout)
        except build_rom.BuildError as error:
            raise ApplicationError(str(error)) from error
    data = bytes(rom_checksums.recalculate(buf, target.checksum_layout))
    try:
        output_checksums = rom_checksums.require_valid(
            data, target.checksum_layout, "calibrated output"
        ).stored
    except rom_checksums.ChecksumError as error:
        raise ApplicationError(str(error)) from error
    return data, output_checksums, efficiency_offsets


def apply(
    source: bytes | bytearray,
    calibration: calibration_file.CalibrationFile,
    *,
    replace_settings: bool = False,
    source_name: str = "<memory>",
) -> Application:
    """Apply ``calibration`` over the fresh build ``source`` in memory."""
    source = bytes(source)
    rom = calibration.rom
    try:
        selected, _detection = build_rom.select_rom(source)
    except build_rom.BuildError as error:
        raise ApplicationError(str(error)) from error
    if selected != rom:
        raise ApplicationError(
            f"{source_name}: is a {selected} image; the calibration file belongs to {rom}"
        )
    target = runtime_targets.load_runtime_target(rom)
    if sha256(target.stock_image.data) != calibration.stock_sha256:
        raise ApplicationError(
            f"calibration file binds stock SHA-256 {calibration.stock_sha256}; "
            f"the registered {rom} stock image differs"
        )
    try:
        input_checksums = rom_checksums.require_valid(
            source, target.checksum_layout, source_name
        ).stored
    except rom_checksums.ChecksumError as error:
        raise ApplicationError(str(error)) from error
    records = _require_fresh_build(source, target, rom, source_name)
    settings = _match_settings(
        calibration, records, replace_settings=replace_settings, source_name=source_name
    )

    data, output_checksums, efficiency_offsets = _apply_and_recalculate(source, target, calibration)

    ranges = calibration_ranges.load(rom)
    permitted = ranges.offsets() | ranges.checksum_offsets | efficiency_offsets
    changed = byte_diff.diff_offsets(source, data)
    outside = changed - permitted
    if outside:
        raise ApplicationError(
            f"calibrated output changes byte {min(outside):#x} outside the "
            "calibration ranges and checksum fields"
        )
    try:
        extract_calibration.extract(data, rom=rom, source_name="calibrated output")
    except extract_calibration.ExtractionError as error:
        raise ApplicationError(str(error)) from error
    _require_misfire_calibration(target, data)

    return Application(
        data=data,
        rom=rom,
        calibration=calibration,
        settings=settings,
        input_sha256=sha256(source),
        input_checksums=dict(input_checksums.items()),
        output_checksums=dict(output_checksums.items()),
        changed_bytes=len(changed),
        checksum_changed_bytes=len(changed & ranges.checksum_offsets),
    )


def manifest_data(
    result: Application,
    input_path: Path | str,
    calibration_path: Path | str,
    calibration_sha256: str,
    output_path: Path | str,
) -> dict[str, object]:
    """Return the deterministic JSON manifest payload for one output."""
    calibration = result.calibration
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "rom": result.rom,
        "input": {
            "path": str(Path(input_path).resolve()),
            "sha256": result.input_sha256,
            "checksums": result.input_checksums,
        },
        "calibration": {
            "path": str(Path(calibration_path).resolve()),
            "sha256": calibration_sha256,
            "stock_sha256": calibration.stock_sha256,
            "source": dict(calibration.source),
            "element_count": len(calibration.elements),
            "byte_count": sum(len(item.data) for item in calibration.elements),
            "settings": dict(result.settings),
        },
        "output": {
            "path": str(Path(output_path).resolve()),
            "sha256": sha256(result.data),
            "md5": md5(result.data),
            "checksums": result.output_checksums,
            "changed_bytes": result.changed_bytes,
            "checksum_changed_bytes": result.checksum_changed_bytes,
            "hardware_status": "UNTESTED",
        },
    }


def artifact_contents(
    result: Application,
    input_path: Path | str,
    calibration_path: Path | str,
    calibration_sha256: str,
    output_path: Path | str,
) -> dict[Path, bytes]:
    output_path = Path(output_path)
    manifest = (
        json.dumps(
            manifest_data(result, input_path, calibration_path, calibration_sha256, output_path),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    return {
        output_path: result.data,
        output_path.with_name(f"{output_path.name}.sha256"): (
            f"{sha256(result.data)} *{output_path.name}\n".encode("ascii")
        ),
        output_path.with_name(f"{output_path.name}.md5"): (
            f"{md5(result.data)} *{output_path.name}\n".encode("ascii")
        ),
        output_path.with_name(f"{output_path.name}.manifest.json"): (manifest.encode("utf-8")),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="fresh build of a stock image")
    parser.add_argument("--calibration", type=Path, required=True, help="local calibration file")
    parser.add_argument("--output", type=Path, required=True, help="output ROM path")
    parser.add_argument(
        "--replace-settings",
        action="store_true",
        help="accept build settings that differ from the extracted settings",
    )
    args = parser.parse_args(argv)

    try:
        output_path = calibration_file.require_local_path(args.output)
        if output_path == args.input.resolve():
            parser.error("input and output paths must differ")
        source = args.input.read_bytes()
        calibration_bytes = args.calibration.read_bytes()
        calibration = calibration_file.loads(
            calibration_bytes.decode("utf-8"), str(args.calibration)
        )
        result = apply(
            source,
            calibration,
            replace_settings=args.replace_settings,
            source_name=str(args.input),
        )
        artifacts = artifact_contents(
            result,
            args.input,
            args.calibration,
            sha256(calibration_bytes),
            output_path,
        )
        created = publish.publish_artifacts(artifacts, output_path)
    except (
        OSError,
        UnicodeError,
        ApplicationError,
        calibration_file.CalibrationFileError,
        publish.PatchError,
    ) as error:
        parser.error(str(error))

    print(f"status=PASS rom={result.rom} input={args.input} input_sha256={result.input_sha256}")
    print(
        f"calibration={args.calibration} elements={len(calibration.elements)} "
        f"settings={','.join(f'{key}:{value}' for key, value in result.settings) or 'none'}"
    )
    print(
        f"output={output_path} status={'created' if created else 'already_exact'} "
        f"sha256={sha256(result.data)} changed_bytes={result.changed_bytes} "
        f"checksum_changed_bytes={result.checksum_changed_bytes}"
    )
    print(f"manifest={output_path.name}.manifest.json hardware_status=UNTESTED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
