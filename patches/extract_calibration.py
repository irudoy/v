"""Extract the calibration and runtime settings of a ROM image.

The input is a registered stock image or an image built from one: the stock
image with calibration edits, a current builder output, or a registered
historical runtime endpoint of the selected ROM. Every difference from the
stock image must lie in the calibration ranges, the builder write sets, the
writes of the registered historical endpoints, or the checksum fields, and
these write sets must hold no runtime or one complete runtime. Partial and
unknown states are rejected with a named reason.

The command writes a local calibration file and, when the source carries
Rolling Launch settings that the current profile schema expresses, a local
build profile with the Rolling Launch and CAN telemetry settings of the
source. A source without runtime settings yields the calibration file only.
A historical Rolling Launch record that the profile schema cannot express is
reported with its fields; the command then writes the calibration file only
and exits with status 3. The Rolling Launch efficiency table derives from F
and is neither a setting nor calibration: the calibration carries F, and a
build or an application derives the table again.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import (  # noqa: E402
    build_rom,
    byte_diff,
    calibration_file,
    calibration_ranges,
    rom_checksums,
    runtime_endpoints,
    runtime_targets,
)
from patches.can_telemetry import can_telemetry  # noqa: E402
from patches.launch_control import launch_control  # noqa: E402
from patches.live_tuning import live_tuning  # noqa: E402
from patches.map_switching import (  # noqa: E402
    apply_map_switching,
    map_switching_cruise_free,
    map_switching_eeprom,
)
from patches.rotational_idle import rotational_idle  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from patches.launch_control import launch_control_layout
    from patches.live_tuning.live_tuning import LiveTuningConfig
    from patches.map_switching.map_switching_cruise_free import CruiseFreeConfig
    from patches.map_switching.map_switching_eeprom import EepromPersistenceConfig
    from patches.rotational_idle.rotational_idle import Calibration as RotationalIdleCalibration

EXIT_SETTINGS_NOT_EXPRESSED = 3
ABSENT = "absent"


class ExtractionError(ValueError):
    """Raised when an image is not a supported extraction input."""


@dataclass(frozen=True)
class Extraction:
    calibration: calibration_file.CalibrationFile
    rolling: launch_control.Calibration | None
    telemetry: can_telemetry.Configuration | None
    unexpressed: tuple[tuple[str, str, int, dict[str, object]], ...]
    map_switching: CruiseFreeConfig | None = None
    map_switching_eeprom: EepromPersistenceConfig | None = None
    rotational_idle: RotationalIdleCalibration | None = None
    live_tuning: LiveTuningConfig | None = None

    @property
    def has_profile(self) -> bool:
        return self.rolling is not None and not self.unexpressed


@dataclass(frozen=True)
class _RuntimeStates:
    map_state: str
    rolling_state: str
    telemetry_state: str
    ri_state: str
    lt_state: str
    reference: bytes


def sha256(data: bytes | bytearray) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def fresh_build_reference(target: runtime_targets.RuntimeTarget) -> bytes:
    """Return the calibration bytes of a fresh stock build of ``target``:
    stock bytes, with each Map 2 through Map 5 slot holding Map 1."""
    data = bytearray(target.stock_image.data)
    for family in target.map_layout.families:
        table = data[family.canonical_address : family.canonical_address + family.byte_length]
        for address in family.copies:
            data[address : address + family.byte_length] = table
    return bytes(data)


def _elements(
    source: bytes,
    reference: bytes,
    ranges: calibration_ranges.CalibrationRanges,
) -> tuple[calibration_file.Element, ...]:
    elements: list[calibration_file.Element] = []
    for item in ranges.ranges:
        start = None
        for offset in range(item.start, item.end + 1):
            differs = offset < item.end and source[offset] != reference[offset]
            if differs and start is None:
                start = offset
            elif not differs and start is not None:
                elements.append(calibration_file.Element(start, bytes(source[start:offset])))
                start = None
    return tuple(elements)


def _rolling_settings(
    source: bytes,
    layout: launch_control_layout.Layout,
    state: str,
) -> tuple[
    bytes,
    launch_control.Calibration | None,
    tuple[tuple[str, str, int, dict[str, object]], ...],
]:
    record = runtime_endpoints.configuration_record(source, layout, state)
    if state != "current":
        endpoint = runtime_endpoints.historical_endpoint(state)
        schema = endpoint.configuration_schema_version
        try:
            fields = runtime_endpoints.historical_configuration_fields(record, schema)
        except runtime_endpoints.EndpointError as error:
            raise ExtractionError(str(error)) from error
        return record, None, (("rolling_launch", state, schema, fields),)
    calibration = launch_control.Calibration.from_bytes(record)
    if not calibration.is_valid() or calibration.to_bytes() != record:
        raise ExtractionError(f"Launch Control record of endpoint {state!r} does not round trip")
    return record, calibration, ()


def _classify_states(
    source: bytes,
    target: runtime_targets.RuntimeTarget,
    ranges: calibration_ranges.CalibrationRanges,
    source_name: str,
) -> _RuntimeStates:
    stock = target.stock_image.data
    if all(source[offset] == stock[offset] for offset in ranges.write_offsets):
        return _RuntimeStates(
            map_state=ABSENT,
            rolling_state=ABSENT,
            telemetry_state=ABSENT,
            ri_state=ABSENT,
            lt_state=ABSENT,
            reference=stock,
        )
    try:
        classification = runtime_endpoints.classify_runtime(source, target, source_name)
    except runtime_endpoints.EndpointError as error:
        raise ExtractionError(str(error)) from error
    return _RuntimeStates(
        map_state="current",
        rolling_state=classification.rolling,
        telemetry_state=classification.telemetry,
        ri_state=classification.rotational_idle,
        lt_state=classification.live_tuning,
        reference=fresh_build_reference(target),
    )


def _extract_map_switching_configs(
    source: bytes,
    target: runtime_targets.RuntimeTarget,
    map_state: str,
    source_name: str,
) -> tuple[CruiseFreeConfig | None, EepromPersistenceConfig | None]:
    map_switching_cfg = None
    if map_state != ABSENT and target.map_layout.cruise_free is not None:
        cf_span = target.map_layout.cruise_free.config
        cf_record = bytes(source[cf_span.start : cf_span.end])
        if cf_record != bytes([0xFF]) * cf_span.size:
            map_switching_cfg = map_switching_cruise_free.CruiseFreeConfig.from_bytes(cf_record)
            if map_switching_cfg.to_bytes() != cf_record:
                raise ExtractionError(f"{source_name}: map_switching record does not round trip")
    map_switching_ee_cfg = None
    if map_state != ABSENT and target.map_layout.eeprom_persistence is not None:
        ee_span = target.map_layout.eeprom_persistence.config
        ee_record = bytes(source[ee_span.start : ee_span.end])
        if ee_record != bytes([0xFF]) * ee_span.size:
            map_switching_ee_cfg = map_switching_eeprom.EepromPersistenceConfig.from_bytes(
                ee_record
            )
            if map_switching_ee_cfg.to_bytes() != ee_record:
                raise ExtractionError(
                    f"{source_name}: map_switching EEPROM record does not round trip"
                )
    return map_switching_cfg, map_switching_ee_cfg


def _extract_ri_and_lt_configs(
    source: bytes,
    target: runtime_targets.RuntimeTarget,
    states: _RuntimeStates,
    selected: str,
    source_name: str,
) -> tuple[RotationalIdleCalibration | None, LiveTuningConfig | None]:
    rotational_idle_cfg = None
    if states.ri_state != ABSENT and target.rotational_idle_layout is not None:
        ri_span = target.rotational_idle_layout.configuration
        ri_record = bytes(source[ri_span.start : ri_span.end])
        rotational_idle_cfg = rotational_idle.Calibration.from_bytes(ri_record)
        if not rotational_idle_cfg.is_valid() or rotational_idle_cfg.to_bytes() != ri_record:
            raise ExtractionError(f"{source_name}: Rotational Idle record does not round trip")
    live_tuning_cfg = None
    if states.lt_state != ABSENT and target.live_tuning_layout is not None:
        lt_span = target.live_tuning_layout.configuration
        lt_record = bytes(source[lt_span.start : lt_span.end])
        try:
            live_tuning_cfg = live_tuning.decode_config(lt_record)
            live_tuning.require_structural_config_for_rom(selected, live_tuning_cfg)
        except ValueError as error:
            raise ExtractionError(
                f"{source_name}: Live Tuning record is invalid: {error}"
            ) from error
        if live_tuning.encode_config(live_tuning_cfg) != lt_record:
            raise ExtractionError(f"{source_name}: Live Tuning record does not round trip")
    return rotational_idle_cfg, live_tuning_cfg


def extract(
    source: bytes | bytearray,
    *,
    rom: str = build_rom.AUTO_ROM,
    source_name: str = "<memory>",
) -> Extraction:
    """Extract the calibration and settings of one image in memory."""
    source = bytes(source)
    try:
        selected, _detection = build_rom.select_rom(source, rom)
    except build_rom.BuildError as error:
        raise ExtractionError(str(error)) from error
    target = runtime_targets.load_runtime_target(selected)
    stock = target.stock_image.data
    if len(source) != len(stock):
        raise ExtractionError(
            f"{source_name}: image has {len(source)} bytes, expected {len(stock)} for {selected}"
        )
    try:
        rom_checksums.require_valid(source, target.checksum_layout, source_name)
    except rom_checksums.ChecksumError as error:
        raise ExtractionError(str(error)) from error

    ranges = calibration_ranges.load(selected)
    # A registered historical endpoint may write outside the current builder
    # write sets; classification then requires exactly one complete endpoint.
    permitted = (
        ranges.write_offsets
        | ranges.checksum_offsets
        | runtime_endpoints.historical_write_offsets(selected)
        | frozenset(offset for item in ranges.window for offset in range(item.start, item.end))
    )
    outside = [
        offset for offset in byte_diff.diff_offsets_sorted(source, stock) if offset not in permitted
    ]
    if outside:
        raise ExtractionError(
            f"{source_name}: change at {outside[0]:#x} is outside the "
            f"calibration ranges of {selected} ({len(outside)} bytes)"
        )

    states = _classify_states(source, target, ranges, source_name)

    settings: list[tuple[str, str]] = []
    rolling: launch_control.Calibration | None = None
    unexpressed: tuple[tuple[str, str, int, dict[str, object]], ...] = ()
    if states.map_state != ABSENT and target.rolling_layout is None:
        rolling = launch_control.Calibration()
    if states.rolling_state != ABSENT and target.rolling_layout is not None:
        record, rolling, unexpressed = _rolling_settings(
            source, target.rolling_layout, states.rolling_state
        )
        # A current record holds logical settings only; a historical record
        # binds its exact bytes, which no current build reproduces.
        settings.append(("rolling_launch", sha256(record)))
    telemetry = None
    if states.telemetry_state != ABSENT and target.telemetry_layout is not None:
        layout = target.telemetry_layout
        record = source[layout.configuration.start : layout.configuration.end]
        telemetry = can_telemetry.Configuration.from_bytes(record)
        if telemetry.to_bytes() != record:
            raise ExtractionError(f"{source_name}: CAN telemetry record does not round trip")
        settings.append(("can_telemetry", sha256(record)))

    map_switching_cfg, map_switching_ee_cfg = _extract_map_switching_configs(
        source, target, states.map_state, source_name
    )
    rotational_idle_cfg, live_tuning_cfg = _extract_ri_and_lt_configs(
        source, target, states, selected, source_name
    )
    calibration = calibration_file.CalibrationFile(
        rom=selected,
        stock_sha256=sha256(stock),
        source=(
            ("sha256", sha256(source)),
            ("map_switching", states.map_state),
            ("rolling_launch", states.rolling_state),
            ("can_telemetry", states.telemetry_state),
        ),
        settings=tuple(settings),
        elements=_elements(source, states.reference, ranges),
    )
    return Extraction(
        calibration=calibration,
        rolling=rolling,
        telemetry=telemetry,
        unexpressed=unexpressed,
        map_switching=map_switching_cfg,
        map_switching_eeprom=map_switching_ee_cfg,
        rotational_idle=rotational_idle_cfg,
        live_tuning=live_tuning_cfg,
    )


def profile_bytes(extraction: Extraction, name: str) -> bytes:
    """Return the verified local profile text of an extraction."""
    if extraction.rolling is None:
        raise ExtractionError("extraction carries no Rolling Launch settings")
    text = build_rom.profile_text(
        name,
        extraction.calibration.rom,
        extraction.rolling,
        extraction.telemetry,
        map_switching=extraction.map_switching,
        map_switching_eeprom_cfg=extraction.map_switching_eeprom,
        rotational_idle_cfg=extraction.rotational_idle,
        live_tuning_cfg=extraction.live_tuning,
    )
    profile = build_rom.parse_profile(text.encode("utf-8"), name)
    telemetry = extraction.telemetry or can_telemetry.default_configuration()
    expected_ms = extraction.map_switching or map_switching_cruise_free.CruiseFreeConfig()
    expected_ee = extraction.map_switching_eeprom or map_switching_eeprom.EepromPersistenceConfig()
    expected_ri = extraction.rotational_idle or rotational_idle.Calibration()
    expected_lt = extraction.live_tuning or build_rom.default_live_tuning_for_scope(
        extraction.calibration.rom
    )
    if (
        profile.calibration != extraction.rolling
        or profile.telemetry != telemetry
        or profile.map_switching != expected_ms
        or profile.map_switching_eeprom != expected_ee
        or profile.rotational_idle != expected_ri
        or profile.live_tuning != expected_lt
    ):
        raise ExtractionError("extracted profile does not round trip")
    return text.encode("utf-8")


def default_paths(source: Path | str) -> tuple[Path, Path]:
    source = Path(source)
    return (
        source.with_name(f"{source.stem}-calibration.toml"),
        source.with_name(f"{source.stem}-profile.toml"),
    )


def _format_fields(fields: Mapping[str, object]) -> str:
    return " ".join(
        f"{key}={list(value) if isinstance(value, tuple) else value}"
        for key, value in fields.items()
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="input ROM image")
    parser.add_argument(
        "--rom",
        default=build_rom.AUTO_ROM,
        metavar="auto|ROM",
        help="exact ROM selector; defaults to immutable-byte detection",
    )
    parser.add_argument(
        "--calibration",
        type=Path,
        help="calibration file; defaults to INPUT-calibration.toml",
    )
    parser.add_argument(
        "--profile",
        type=Path,
        help="build profile; defaults to INPUT-profile.toml",
    )
    args = parser.parse_args(argv)
    default_calibration, default_profile = default_paths(args.input)
    calibration_path = args.calibration or default_calibration
    profile_path = args.profile or default_profile

    try:
        paths = (
            args.input.resolve(),
            calibration_file.require_local_path(calibration_path),
            calibration_file.require_local_path(profile_path),
        )
        if len(set(paths)) != len(paths):
            parser.error("input, calibration, and profile paths must differ")
        source = args.input.read_bytes()
        extraction = extract(source, rom=args.rom, source_name=str(args.input))
        artifacts = {paths[1]: calibration_file.dumps(extraction.calibration).encode("utf-8")}
        if extraction.has_profile:
            artifacts[paths[2]] = profile_bytes(extraction, f"extracted-{args.input.stem}")
        created = apply_map_switching.publish_artifacts(
            artifacts, paths[1], kind="calibration artifact"
        )
    except (
        OSError,
        ExtractionError,
        build_rom.BuildError,
        calibration_file.CalibrationFileError,
        apply_map_switching.PatchError,
    ) as error:
        parser.error(str(error))

    calibration = extraction.calibration
    source_state = " ".join(f"{key}={value}" for key, value in calibration.source[1:])
    print(f"rom={calibration.rom} source={args.input} source_sha256={calibration.source[0][1]}")
    print(f"source_runtime {source_state}")
    for path in artifacts:
        state = "created" if path in created else "already_exact"
        print(f"output={path} status={state}")
    print(
        f"calibration_elements={len(calibration.elements)} "
        f"calibration_bytes={sum(len(item.data) for item in calibration.elements)}"
    )
    if extraction.unexpressed:
        for component, record, schema_version, fields in extraction.unexpressed:
            print(
                f"{component} record={record} schema={schema_version} "
                f"is not expressible by profile schema "
                f"{build_rom.PROFILE_SCHEMA_VERSION}: {_format_fields(fields)}"
            )
        print("status=PARTIAL profile=not_written")
        return EXIT_SETTINGS_NOT_EXPRESSED
    if not extraction.has_profile:
        print("status=PASS profile=not_written reason=source carries no Rolling Launch settings")
        return 0
    print("status=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
