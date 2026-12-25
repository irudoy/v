"""Build one complete production ROM with every supported firmware runtime.

The CLI detects the exact ROM identity from immutable image bytes by default or
accepts an explicit ``--rom`` selector. Exact-code families share their
canonical executable profile, while near-code and cross-generation targets use
explicit address layouts and independently assembled payloads. Each member
retains its own calibration, identity, capabilities, and checksum layout.

The default input is byte-identical to the registered stock image of the
selected ROM. ``--upgrade`` validates an existing image, extracts its calibration
and expressed runtime settings, and transfers them over a fresh stock build. The
Rolling Launch settings of a historical endpoint have no current form: such an
image upgrades with an explicit ``--profile`` or with
``--disable-launch-control``. The builder derives the Launch Control
efficiency table from the F table of the image it writes.
The separate ``extract_calibration.py`` and ``apply_calibration.py`` commands
expose those transfer stages for an explicit local workflow.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_checksums  # noqa: E402

from patches import calibration_file, runtime_targets  # noqa: E402
from patches._build_rom_profile import (  # noqa: E402
    load_profile,
    parse_profile,
    profile_text,
)
from patches._build_rom_types import (  # noqa: E402
    AUTO_ROM,
    CANONICAL_ROM,
    DISABLED_PROFILE_NAME,
    LAUNCH_CONTROL_INTEGER_KEYS,
    LAUNCH_CONTROL_PROFILE_KEYS,
    LAUNCH_CONTROL_SLOT_KEYS,
    LIVE_TUNING_PROFILE_KEYS,
    MANIFEST_SCHEMA_VERSION,
    MAP_SWITCHING_EEPROM_KEYS,
    MAP_SWITCHING_INTEGER_KEYS,
    MAP_SWITCHING_PROFILE_KEYS,
    PROFILE_OPTIONAL_ROOT_KEYS,
    PROFILE_REQUIRED_ROOT_KEYS,
    PROFILE_SCHEMA_VERSION,
    ROM_SERIES,
    ROTATIONAL_IDLE_INTEGER_KEYS,
    ROTATIONAL_IDLE_PROFILE_KEYS,
    ROTATIONAL_IDLE_SLOT_KEYS,
    RUNTIME_MAGIC_HEADERS,
    SUPPORTED_ROMS,
    TELEMETRY_PROFILE_KEYS,
    TOOL_NAME,
    TRIM_AXIS_ADDRESS,
    TRIM_POINTS,
    TRIM_TABLE_ADDRESS,
    BuildError,
    BuildResult,
    Profile,
    SeriesContext,
    _component_offsets,
    _require_stock,
    _series_context,
    _validate_preservation,
    builtin_profile,
    default_live_tuning_for_scope,
    efficiency_table,
    md5,
    select_rom,
    sha256,
    write_efficiency_table,
)
from patches._build_rom_workflows import (  # noqa: E402
    RefreshError,
    _format_checksums,
    artifact_contents,
    build_superseded_image,
    default_output_path,
    manifest_data,
    refresh_launch_control,
    upgrade_image,
    write_artifacts,
    write_refresh_artifacts,
)
from patches.can_telemetry import apply_can_telemetry, can_telemetry, can_telemetry_profile  # noqa: E402
from patches.launch_control import apply_launch_control  # noqa: E402
from patches.live_tuning import apply_live_tuning, live_tuning  # noqa: E402
from patches.map_switching import (  # noqa: E402
    apply_map_switching,
    map_switching_cruise_free,
    map_switching_eeprom,
)
from patches.rotational_idle import apply_rotational_idle, rotational_idle  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

_default_live_tuning_for_scope = default_live_tuning_for_scope

__all__ = [
    "AUTO_ROM",
    "CANONICAL_ROM",
    "DISABLED_PROFILE_NAME",
    "LAUNCH_CONTROL_INTEGER_KEYS",
    "LAUNCH_CONTROL_PROFILE_KEYS",
    "LAUNCH_CONTROL_SLOT_KEYS",
    "LIVE_TUNING_PROFILE_KEYS",
    "MANIFEST_SCHEMA_VERSION",
    "MAP_SWITCHING_EEPROM_KEYS",
    "MAP_SWITCHING_INTEGER_KEYS",
    "MAP_SWITCHING_PROFILE_KEYS",
    "PROFILE_OPTIONAL_ROOT_KEYS",
    "PROFILE_REQUIRED_ROOT_KEYS",
    "PROFILE_SCHEMA_VERSION",
    "ROM_SERIES",
    "ROOT",
    "ROTATIONAL_IDLE_INTEGER_KEYS",
    "ROTATIONAL_IDLE_PROFILE_KEYS",
    "ROTATIONAL_IDLE_SLOT_KEYS",
    "RUNTIME_MAGIC_HEADERS",
    "SUPPORTED_ROMS",
    "TELEMETRY_PROFILE_KEYS",
    "TOOL_NAME",
    "TRIM_AXIS_ADDRESS",
    "TRIM_POINTS",
    "TRIM_TABLE_ADDRESS",
    "BuildError",
    "BuildResult",
    "Profile",
    "RefreshError",
    "SeriesContext",
    "apply_can_telemetry",
    "apply_launch_control",
    "apply_live_tuning",
    "apply_map_switching",
    "apply_rotational_idle",
    "artifact_contents",
    "build_image",
    "build_superseded_image",
    "builtin_profile",
    "default_live_tuning_for_scope",
    "default_output_path",
    "efficiency_table",
    "load_profile",
    "main",
    "manifest_data",
    "md5",
    "parse_profile",
    "profile_text",
    "refresh_launch_control",
    "select_rom",
    "sha256",
    "upgrade_image",
    "write_artifacts",
    "write_efficiency_table",
]


@dataclass(frozen=True)
class _StageOutputs:
    map_stage: bytes
    rolling_stage: bytes
    telemetry_stage: bytes
    rotational_idle_stage: bytes
    final_data: bytes
    launch_result: apply_launch_control.PatchResult | None
    telemetry_result: apply_can_telemetry.PatchResult | None
    ri_result: apply_rotational_idle.PatchResult | None
    lt_result: apply_live_tuning.PatchResult | None
    efficiency_bytes: bytes
    cruise_free_bytes: bytes
    eeprom_bytes: bytes


def _validate_profile(
    profile: Profile | None,
    selected_rom: str,
    context: SeriesContext,
    target: runtime_targets.RuntimeTarget,
) -> Profile:
    if profile is None:
        profile = builtin_profile(context.key)
    if not isinstance(profile, Profile):
        raise BuildError("profile must be a build_rom.Profile")
    if profile.rom not in (selected_rom, context.key):
        raise BuildError(
            f"profile scope {profile.rom!r} does not match selected ROM "
            f"{selected_rom!r} or series {context.key!r}"
        )
    if (
        not isinstance(profile.telemetry, can_telemetry.Configuration)
        or not profile.telemetry.is_valid()
    ):
        raise BuildError("profile CAN telemetry configuration is invalid")
    if target.rolling_layout is not None and not profile.calibration.is_valid():
        raise BuildError("Rolling Launch calibration is invalid")
    if target.rolling_layout is None and (
        profile.calibration.stationary_enable_mask != 0
        or profile.calibration.rolling_enable_mask != 0
    ):
        raise BuildError(
            f"{selected_rom}: Launch Control is unsupported; profile "
            "must leave stationary_enabled_maps and rolling_enabled_maps empty"
        )
    _validate_profile_extensions(profile, selected_rom, target)
    return profile


def _validate_live_tuning_profile(
    profile: Profile,
    selected_rom: str,
    target: runtime_targets.RuntimeTarget,
) -> None:
    if not isinstance(profile.live_tuning, live_tuning.LiveTuningConfig):
        raise BuildError("profile Live Tuning configuration is invalid")
    if target.live_tuning_layout is None:
        if profile.live_tuning_explicit or profile.live_tuning != default_live_tuning_for_scope(
            selected_rom
        ):
            raise BuildError(f"{selected_rom}: Live Tuning settings are not supported on this ROM")
        return
    try:
        live_tuning.require_structural_config_for_rom(selected_rom, profile.live_tuning)
    except ValueError as error:
        raise BuildError(f"profile Live Tuning configuration is invalid: {error}") from error


def _validate_profile_extensions(
    profile: Profile,
    selected_rom: str,
    target: runtime_targets.RuntimeTarget,
) -> None:
    if (
        not isinstance(profile.map_switching, map_switching_cruise_free.CruiseFreeConfig)
        or not profile.map_switching.is_valid()
    ):
        raise BuildError("profile map_switching configuration is invalid")
    if (
        not isinstance(
            profile.map_switching_eeprom,
            map_switching_eeprom.EepromPersistenceConfig,
        )
        or not profile.map_switching_eeprom.is_valid()
    ):
        raise BuildError("profile map_switching EEPROM persistence configuration is invalid")
    map_layout = target.map_layout
    if (
        map_layout.cruise_free is None
        and profile.map_switching != map_switching_cruise_free.CruiseFreeConfig()
    ):
        raise BuildError(
            f"{selected_rom}: cruise-free map switching settings are not supported on this ROM"
        )
    if (
        map_layout.eeprom_persistence is None
        and profile.map_switching_eeprom != map_switching_eeprom.EepromPersistenceConfig()
    ):
        raise BuildError(
            f"{selected_rom}: EEPROM persistence settings are not supported on this ROM"
        )
    if (
        not isinstance(profile.rotational_idle, rotational_idle.Calibration)
        or not profile.rotational_idle.is_valid()
    ):
        raise BuildError("profile Rotational Idle configuration is invalid")
    if (
        target.rotational_idle_layout is None
        and profile.rotational_idle != rotational_idle.Calibration()
    ):
        raise BuildError(f"{selected_rom}: Rotational Idle settings are not supported on this ROM")
    _validate_live_tuning_profile(profile, selected_rom, target)


def _compose_stages(
    source: bytes,
    target: runtime_targets.RuntimeTarget,
    profile: Profile,
    *,
    source_name: str,
    selected_rom: str,
) -> _StageOutputs:
    map_layout = target.map_layout
    launch_layout = target.rolling_layout
    telemetry_layout = target.telemetry_layout
    ri_layout = target.rotational_idle_layout
    lt_layout = target.live_tuning_layout
    checksum_layout = target.checksum_layout
    cruise_free_bytes = (
        profile.map_switching.to_bytes() if map_layout.cruise_free is not None else None
    )
    eeprom_bytes = (
        profile.map_switching_eeprom.to_bytes()
        if map_layout.eeprom_persistence is not None
        else None
    )

    map_result = apply_map_switching.patch_image(
        source,
        layout=map_layout,
        blobs=target.map_payloads,
        source_name=f"{source_name} {selected_rom}",
        stock_image=target.stock_image,
        checksum_layout=checksum_layout,
        cruise_free_config=cruise_free_bytes,
        eeprom_config=eeprom_bytes,
    )
    map_stage = map_result.data

    launch_result = None
    efficiency_bytes = b""
    if launch_layout is not None:
        # A build starts from the stock image, whose F derives E; a
        # calibration transfer derives E again from the transferred F.
        efficiency = efficiency_table(source)
        efficiency_bytes = efficiency.to_bytes()
        launch_result = apply_launch_control.patch_image(
            map_stage,
            calibration=profile.calibration,
            efficiency=efficiency,
            map_layout=map_layout,
            rolling_layout=launch_layout,
            map_payloads=target.map_payloads,
            rolling_payloads=target.rolling_payloads,
            source_name=f"{source_name} complete map stage",
            expected_source_sha256=sha256(map_stage),
            checksum_layout=checksum_layout,
        )
        rolling_stage = launch_result.data
    else:
        rolling_stage = map_stage

    telemetry_result = None
    if telemetry_layout is not None:
        telemetry_result = apply_can_telemetry.patch_image(
            rolling_stage,
            configuration=profile.telemetry,
            telemetry_layout=telemetry_layout,
            telemetry_payloads=target.telemetry_payloads,
            launch_layout=launch_layout,
            launch_payloads=target.rolling_payloads,
            source_name=f"{source_name} complete lower runtime stage",
            expected_source_sha256=sha256(rolling_stage),
            checksum_layout=checksum_layout,
            require_rolling_endpoint=launch_layout is not None,
        )
        telemetry_stage = telemetry_result.data
    else:
        telemetry_stage = rolling_stage

    ri_result = None
    if ri_layout is not None:
        ri_result = apply_rotational_idle.patch_image(
            telemetry_stage,
            calibration=profile.rotational_idle,
            ri_layout=ri_layout,
            ri_payloads=target.rotational_idle_payloads,
            telemetry_layout=telemetry_layout,
            telemetry_payloads=target.telemetry_payloads,
            source_name=f"{source_name} complete CAN telemetry stage",
            expected_source_sha256=sha256(telemetry_stage),
            checksum_layout=checksum_layout,
        )
        rotational_idle_stage = ri_result.data
    else:
        rotational_idle_stage = telemetry_stage

    lt_result = None
    if lt_layout is not None:
        lt_result = apply_live_tuning.patch_image(
            rotational_idle_stage,
            configuration=profile.live_tuning,
            layout=lt_layout,
            blobs=target.live_tuning_payloads,
            telemetry_layout=telemetry_layout,
            telemetry_payloads=target.telemetry_payloads,
            ri_layout=ri_layout,
            ri_payloads=target.rotational_idle_payloads,
            map_layout=map_layout,
            map_payloads=target.map_payloads,
            source_name=(
                f"{source_name} complete Map Switching stage"
                if lt_layout.standalone_can
                else f"{source_name} complete Rotational Idle stage"
            ),
            expected_source_sha256=sha256(rotational_idle_stage),
            checksum_layout=checksum_layout,
        )
        final_data = lt_result.data
    else:
        final_data = rotational_idle_stage

    return _StageOutputs(
        map_stage=map_stage,
        rolling_stage=rolling_stage,
        telemetry_stage=telemetry_stage,
        rotational_idle_stage=rotational_idle_stage,
        final_data=final_data,
        launch_result=launch_result,
        telemetry_result=telemetry_result,
        ri_result=ri_result,
        lt_result=lt_result,
        efficiency_bytes=efficiency_bytes,
        cruise_free_bytes=cruise_free_bytes or b"",
        eeprom_bytes=eeprom_bytes or b"",
    )


def build_image(
    source: bytes | bytearray,
    *,
    rom: str = AUTO_ROM,
    profile: Profile | None = None,
    source_name: str = "<memory>",
) -> BuildResult:
    """Build and verify one complete ROM from its registered stock image
    without writing files."""
    source = bytes(source)
    selected_rom, detection = select_rom(source, rom)
    context = _series_context(selected_rom)
    try:
        target = runtime_targets.load_runtime_target(selected_rom)
    except runtime_targets.RuntimeTargetError as error:
        raise BuildError(str(error)) from error
    source_verification = _require_stock(source, source_name, target)
    validated_profile = _validate_profile(profile, selected_rom, context, target)

    try:
        component_offsets = _component_offsets(
            target.map_layout,
            target.rolling_layout,
            target.telemetry_layout,
            target.checksum_layout,
            ri_layout=target.rotational_idle_layout,
            lt_layout=target.live_tuning_layout,
        )
        stages = _compose_stages(
            source,
            target,
            validated_profile,
            source_name=source_name,
            selected_rom=selected_rom,
        )
        output_verification = rom_checksums.require_valid(
            stages.final_data,
            target.checksum_layout,
            f"complete {selected_rom} output",
        )
    except (
        BuildError,
        ValueError,
        rom_checksums.ChecksumError,
        runtime_targets.RuntimeTargetError,
        apply_map_switching.PatchError,
        apply_launch_control.PatchError,
        apply_can_telemetry.PatchError,
        apply_rotational_idle.PatchError,
        apply_live_tuning.PatchError,
    ) as error:
        if isinstance(error, BuildError):
            raise
        raise BuildError(str(error)) from error

    changed, permitted, checksum_changed = _validate_preservation(
        source, stages.final_data, component_offsets, target.checksum_layout
    )
    launch_result = stages.launch_result
    telemetry_result = stages.telemetry_result
    ri_result = stages.ri_result
    lt_result = stages.lt_result

    return BuildResult(
        data=stages.final_data,
        rom=selected_rom,
        series=context.key,
        detection=detection,
        profile=validated_profile,
        configuration=(b"" if launch_result is None else launch_result.configuration),
        telemetry_configuration=(
            b"" if telemetry_result is None else telemetry_result.configuration
        ),
        telemetry_mailbox_record=(
            b"" if telemetry_result is None else telemetry_result.mailbox_record
        ),
        source_sha256=sha256(source),
        map_stage_sha256=sha256(stages.map_stage),
        rolling_stage_sha256=sha256(stages.rolling_stage),
        output_sha256=sha256(stages.final_data),
        output_md5=md5(stages.final_data),
        source_checksums=source_verification.stored,
        output_checksums=output_verification.stored,
        retained_checksum_calculations=tuple(
            (field, getattr(output_verification.calculated, field))
            for field in output_verification.retained
        ),
        changed_bytes=changed,
        permitted_write_bytes=permitted,
        checksum_changed_bytes=checksum_changed,
        map_instruction_count=target.map_layout.assembled_instruction_count,
        rolling_instruction_count=(0 if launch_result is None else launch_result.instruction_count),
        rolling_code_entry_count=(0 if launch_result is None else launch_result.code_entry_count),
        telemetry_instruction_count=(
            0 if telemetry_result is None else telemetry_result.instruction_count
        ),
        telemetry_code_entry_count=(
            0 if telemetry_result is None else telemetry_result.code_entry_count
        ),
        diagnostic_count=(0 if launch_result is None else launch_result.diagnostic_count),
        rolling_efficiency=stages.efficiency_bytes,
        map_switching_configuration=stages.cruise_free_bytes,
        map_switching_eeprom_configuration=stages.eeprom_bytes,
        telemetry_stage_sha256=sha256(stages.telemetry_stage),
        rotational_idle_configuration=(b"" if ri_result is None else ri_result.configuration),
        rotational_idle_instruction_count=(0 if ri_result is None else ri_result.instruction_count),
        rotational_idle_code_entry_count=(0 if ri_result is None else ri_result.code_entry_count),
        rotational_idle_diagnostic_count=(0 if ri_result is None else ri_result.diagnostic_count),
        rotational_idle_stage_sha256=sha256(stages.rotational_idle_stage),
        live_tuning_configuration=(b"" if lt_result is None else lt_result.configuration),
        live_tuning_instruction_count=(0 if lt_result is None else lt_result.instruction_count),
        live_tuning_code_entry_count=(0 if lt_result is None else lt_result.code_entry_count),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="input ROM image")
    parser.add_argument(
        "--rom",
        default=AUTO_ROM,
        metavar="auto|ROM",
        help="exact ROM selector; defaults to immutable-byte detection",
    )
    parser.add_argument(
        "--profile",
        type=Path,
        help="strict local TOML calibration profile",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="output path; defaults to INPUT-complete.bin",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="build and verify in memory without writing artifacts",
    )
    parser.add_argument(
        "--upgrade",
        action="store_true",
        help="preserve calibration and runtime settings from a registered existing image; "
        "--profile replaces its Rolling Launch settings",
    )
    parser.add_argument(
        "--disable-launch-control",
        action="store_true",
        help="with --upgrade, build with Launch Control disabled on every map",
    )
    parser.add_argument(
        "--allow-supersession",
        action="store_true",
        help=(
            "opt-in factory ROM supersession (v2 -> v3): validate a full source "
            "ECU backup against defs/rom-supersessions.toml, build on registered "
            "stock target v3, and splice source low-ROM [0x0000..0x8200)"
        ),
    )
    parser.add_argument(
        "--discard-source-calibrations",
        action="store_true",
        help=(
            "with --allow-supersession, explicitly discard source calibrations "
            "and build on the clean target stock baseline"
        ),
    )
    parser.add_argument(
        "--refresh-launch-control",
        action="store_true",
        help=(
            "normalize an existing LCCF v1 image by rewriting its 82-byte "
            "efficiency table E[0..40] from stock F, recalculating checksums, "
            "and verifying with preflash"
        ),
    )
    return parser


def _print_build_summary(result: BuildResult, input_path: Path) -> None:
    calibration = result.profile.calibration
    print(f"status=PASS series={result.series} rom={result.rom} detection={result.detection}")
    if result.supersession is not None:
        sup = result.supersession
        print(
            f"supersession={sup['source_rom_id']}->{sup['target_rom_id']} "
            f"bootloader_sha256={sup['bootloader_sha256']} "
            f"discard_source_calibrations={str(sup['discard_source_calibrations']).lower()}"
        )
    print(
        f"source={input_path} source_sha256={result.source_sha256} "
        f"source_checksums={_format_checksums(result.source_checksums)}"
    )
    print(
        f"profile={result.profile.name} "
        f"stationary_enable_mask={calibration.stationary_enable_mask:#04x} "
        f"rolling_enable_mask={calibration.rolling_enable_mask:#04x} "
        f"configuration={result.configuration.hex()}"
    )
    telemetry = result.profile.telemetry
    print(
        f"can_telemetry_enabled={str(telemetry.enabled).lower()} "
        f"can_id={telemetry.can_id:#05x} "
        f"schema_crc16={can_telemetry_profile.load_manifest().schema_crc16:#06x} "
        f"tick_divisor={telemetry.tick_divisor} "
        f"configuration={result.telemetry_configuration.hex()} "
        f"mailbox_record={result.telemetry_mailbox_record.hex()}"
    )
    print(
        f"map_stage_sha256={result.map_stage_sha256} "
        f"rolling_stage_sha256={result.rolling_stage_sha256}"
    )
    print(
        f"output_sha256={result.output_sha256} md5={result.output_md5} "
        f"output_checksums={_format_checksums(result.output_checksums)}"
    )
    for field, calculated in result.retained_checksum_calculations:
        stored = getattr(result.output_checksums, field)
        print(f"retained_checksum={field} stored={stored:#x} calculated={calculated:#x}")
    print(
        f"changed_bytes={result.changed_bytes} "
        f"permitted_write_bytes={result.permitted_write_bytes} "
        f"checksum_changed_bytes={result.checksum_changed_bytes}"
    )


def _run_build_mode(args: argparse.Namespace) -> BuildResult:
    source = args.input.read_bytes()
    profile = load_profile(args.profile) if args.profile else None
    if args.disable_launch_control:
        selected, _detection = select_rom(source, args.rom)
        profile = builtin_profile(_series_context(selected).key)
    if args.allow_supersession:
        return build_superseded_image(
            source,
            rom=args.rom,
            profile=profile,
            source_name=str(args.input),
            discard_source_calibrations=args.discard_source_calibrations,
        )
    if args.upgrade:
        return upgrade_image(source, rom=args.rom, source_name=str(args.input), profile=profile)
    return build_image(source, rom=args.rom, profile=profile, source_name=str(args.input))


def _run_refresh_mode(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if (
        args.upgrade
        or args.profile
        or args.verify_only
        or args.disable_launch_control
        or args.allow_supersession
        or args.discard_source_calibrations
    ):
        parser.error(
            "--refresh-launch-control cannot be combined with --upgrade, "
            "--profile, --verify-only, --disable-launch-control, "
            "--allow-supersession, or --discard-source-calibrations"
        )
    if args.output is None:
        parser.error("--refresh-launch-control requires --output")
    try:
        output = calibration_file.require_local_path(args.output)
    except (OSError, calibration_file.CalibrationFileError) as error:
        parser.error(str(error))
    if output == args.input.resolve():
        parser.error("input and output paths must differ")
    try:
        source = args.input.read_bytes()
        data, report = refresh_launch_control(source, rom=args.rom)
        digest, _created = write_refresh_artifacts(source, data, report, args.input, output)
    except (
        OSError,
        RefreshError,
        calibration_file.CalibrationFileError,
        apply_map_switching.PatchError,
    ) as error:
        parser.error(str(error))
    print(f"status=PASS rom={report.rom} output={output} sha256={digest} hardware_status=UNTESTED")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.refresh_launch_control:
        return _run_refresh_mode(parser, args)
    if args.disable_launch_control and (not args.upgrade or args.profile):
        parser.error("--disable-launch-control takes --upgrade and no --profile")
    if args.discard_source_calibrations and not args.allow_supersession:
        parser.error("--discard-source-calibrations requires --allow-supersession")
    if args.allow_supersession and args.upgrade:
        parser.error("--allow-supersession cannot be combined with --upgrade")

    try:
        result = _run_build_mode(args)
    except (OSError, BuildError) as error:
        parser.error(str(error))

    _print_build_summary(result, args.input)

    if args.verify_only:
        print("no ROM file was written")
        return 0

    try:
        output_path = args.output or default_output_path(args.input)
        if output_path.resolve() == args.input.resolve():
            parser.error("input and output paths must differ")
        created = write_artifacts(result, args.input, output_path)
    except (OSError, BuildError) as error:
        parser.error(str(error))
    state = "created" if created else "already_exact"
    print(f"output={output_path} status={state} artifacts=4")
    print(f"manifest={output_path.name}.manifest.json hardware_status=UNTESTED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
