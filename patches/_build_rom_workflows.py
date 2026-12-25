"""Supersession splice, upgrade transfer, manifest rendering, and artifact writers."""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING

from romcore import rom_checksums, rom_homology
from romcore.rom import has_valid_boot_header_flags

from patches import runtime_targets
from patches._build_rom_types import (
    AUTO_ROM,
    MANIFEST_SCHEMA_VERSION,
    PROFILE_SCHEMA_VERSION,
    RUNTIME_MAGIC_HEADERS,
    SUPPORTED_ROMS,
    TOOL_NAME,
    BuildError,
    BuildResult,
    Profile,
    _component_offsets,
    _validate_preservation,
    default_live_tuning_for_scope,
    md5,
    select_rom,
    sha256,
    write_efficiency_table,
)
from patches.can_telemetry import can_telemetry, can_telemetry_profile
from patches.launch_control import launch_control
from patches.live_tuning import live_tuning
from patches.map_switching import (
    apply_map_switching,
    map_switching_cruise_free,
    map_switching_eeprom,
)
from patches.rotational_idle import rotational_idle
from tools import rom_supersessions

if TYPE_CHECKING:
    from collections.abc import Mapping

    from patches import preflash


class RefreshError(ValueError):
    """The image cannot be normalized without changing independent facts."""


def refresh_launch_control(
    source: bytes | bytearray,
    *,
    rom: str = AUTO_ROM,
) -> tuple[bytes, preflash.ImageReport]:
    """Derive the Launch Control efficiency table E[0..40] from stock F.

    The input must carry a valid LCCF v1 Launch Control record. Rewrites the
    82-byte efficiency table from stock spark-efficiency table F of the image,
    recalculates checksums, and verifies the result with preflash.
    """
    from patches import preflash  # noqa: PLC0415

    source = bytes(source)
    try:
        rom, _ = select_rom(source, rom)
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
        write_efficiency_table(data, target.rolling_layout)
        recalculated = bytes(rom_checksums.recalculate(data, target.checksum_layout))
        report = preflash.check_image(recalculated, rom)
    except (
        BuildError,
        preflash.PreflashError,
        runtime_targets.RuntimeTargetError,
        ValueError,
    ) as error:
        raise RefreshError(str(error)) from error
    return recalculated, report


def _scan_runtime_magics(data: bytes) -> tuple[str, ...]:
    """Return any known runtime configuration magic headers found at or above 0x8200."""
    body = data[rom_supersessions.LOW_ROM_END :]
    return tuple(magic.decode("ascii") for magic in RUNTIME_MAGIC_HEADERS if magic in body)


def _call_facade_build_image(
    source: bytes,
    *,
    rom: str,
    profile: Profile | None,
    source_name: str,
) -> BuildResult:
    build_fn = sys.modules["patches.build_rom"].build_image
    result = build_fn(source, rom=rom, profile=profile, source_name=source_name)
    if not isinstance(result, BuildResult):
        raise BuildError("build_image returned unexpected result type")
    return result


def _resolve_supersession_target(
    source_rom_id: str,
    entry: rom_supersessions.Supersession,
    rom: str,
    source_name: str,
) -> tuple[str, str]:
    requested = str(rom).strip()
    if requested.lower() == AUTO_ROM:
        target_rom = entry.target
        detection = "supersession-auto"
    else:
        selected_target = requested.upper()
        if selected_target != entry.target:
            raise BuildError(
                f"{source_name}: declared supersession for {source_rom_id} "
                f"targets {entry.target}, not {selected_target}"
            )
        target_rom = entry.target
        detection = "supersession-explicit"

    if target_rom not in SUPPORTED_ROMS:
        raise BuildError(
            f"{source_name}: supersession target {target_rom} is not a "
            f"runtime-supported builder target ({', '.join(SUPPORTED_ROMS)})"
        )
    return target_rom, detection


def _validate_supersession_source(
    source: bytes,
    source_rom_id: str,
    entry: rom_supersessions.Supersession,
    *,
    source_name: str,
    discard_source_calibrations: bool,
) -> tuple[int, str, int]:
    try:
        key32, bl_sha = rom_supersessions.verify_source_image(
            entry, source, source_name=source_name
        )
        boot_ok, boot_stored, boot_calc = rom_supersessions.verify_boot_sum16(source)
    except rom_supersessions.SupersessionError as error:
        raise BuildError(str(error)) from error
    if not boot_ok:
        raise BuildError(
            f"{source_name}: source {source_rom_id} boot_sum16 mismatch "
            f"(stored={boot_stored:#06x}, calculated={boot_calc:#06x})"
        )
    if not has_valid_boot_header_flags(source):
        raise BuildError(
            f"{source_name}: source {source_rom_id} low-ROM boot header flags invalid "
            f"(0x8000=0x{source[0x8000]:02x}, 0x8080=0x{source[0x8080]:02x})"
        )

    found_magics = _scan_runtime_magics(source)
    if found_magics and not discard_source_calibrations:
        raise BuildError(
            f"{source_name}: source {source_rom_id} carries runtime magic headers "
            f"({', '.join(found_magics)}); pass --discard-source-calibrations to "
            f"explicitly discard source calibrations and build clean {entry.target} baseline"
        )

    try:
        registered_images = rom_homology.load_images(include_parked=True)
    except rom_homology.HomologyError as error:
        raise BuildError(f"ROM image registry is invalid: {error}") from error

    splice_offset = rom_supersessions.LOW_ROM_END
    if source_rom_id in registered_images:
        stock_v2 = registered_images[source_rom_id].data
        if source[splice_offset:] != stock_v2[splice_offset:] and not discard_source_calibrations:
            raise BuildError(
                f"{source_name}: source {source_rom_id} differs from registered stock "
                "above 0x8200; pass --discard-source-calibrations to explicitly "
                f"discard source calibrations and build clean {entry.target} baseline"
            )
    elif not discard_source_calibrations:
        raise BuildError(
            f"{source_name}: source {source_rom_id} is not registered in "
            "rom-images/roms.csv so calibrations cannot be verified as stock; "
            "pass --discard-source-calibrations to explicitly build on clean "
            f"{entry.target} stock baseline"
        )
    return key32, bl_sha, boot_stored


def _verify_spliced_output(
    source: bytes,
    built_v3: BuildResult,
    target: runtime_targets.RuntimeTarget,
    entry: rom_supersessions.Supersession,
    *,
    source_name: str,
) -> tuple[bytes, rom_checksums.ChecksumVerification]:
    source_rom_id = entry.source
    target_rom = entry.target
    splice_offset = rom_supersessions.LOW_ROM_END
    spliced = source[:splice_offset] + built_v3.data[splice_offset:]
    if len(spliced) != len(built_v3.data) or len(spliced) != entry.flash_size:
        raise BuildError(
            f"{source_name}: spliced output size {len(spliced):#x} differs from "
            f"target size {len(built_v3.data):#x}"
        )
    if spliced[:splice_offset] != source[:splice_offset]:
        raise BuildError(f"{source_name}: spliced low-ROM [0x0000..0x8200) differs from source")
    if spliced[splice_offset:] != built_v3.data[splice_offset:]:
        raise BuildError(
            f"{source_name}: spliced application [0x8200..end) differs from built {target_rom}"
        )

    verify_layout = target.checksum_layout
    if verify_layout.build_stock_prefix is not None:
        prefix = verify_layout.build_stock_prefix
        if prefix.end > splice_offset:
            raise BuildError(
                f"{source_name}: target {target_rom} build_stock_prefix.end "
                f"({prefix.end:#x}) exceeds low-ROM splice boundary ({splice_offset:#x})"
            )
        if prefix.retained_sum16 == "vector_sum16":
            vector_domain = next(
                (d for d in verify_layout.sum16_domains if d.key == "vector_sum16"),
                None,
            )
            if vector_domain is None:
                raise BuildError(
                    f"{source_name}: target {target_rom} layout lacks vector_sum16 domain"
                )
            off = vector_domain.field
            expected_word = target.stock_image.data[off : off + 2]
            actual_word = source[off : off + 2]
            if actual_word != expected_word:
                raise BuildError(
                    f"{source_name}: source {source_rom_id} retained vector_sum16 at "
                    f"{off:#x} (0x{int.from_bytes(actual_word, 'big'):04x}) differs from "
                    f"target {target_rom} (0x{int.from_bytes(expected_word, 'big'):04x})"
                )
        verify_layout = replace(
            verify_layout,
            build_stock_prefix=replace(
                prefix,
                sha256=sha256(source[: prefix.end]),
            ),
        )
    try:
        spliced_verification = rom_checksums.require_valid(
            spliced,
            verify_layout,
            f"spliced {source_rom_id}->{target_rom} output",
        )
    except rom_checksums.ChecksumError as error:
        raise BuildError(str(error)) from error
    return spliced, spliced_verification


def build_superseded_image(  # noqa: PLR0913
    source: bytes | bytearray,
    *,
    rom: str = AUTO_ROM,
    profile: Profile | None = None,
    source_name: str = "<memory>",
    discard_source_calibrations: bool = False,
    supersessions: dict[str, rom_supersessions.Supersession] | None = None,
) -> BuildResult:
    """Build a complete runtime image on declared target v3 and splice source v2 low-ROM."""
    source = bytes(source)
    try:
        registry = rom_supersessions.load_registry() if supersessions is None else supersessions
        rom_supersessions.check_single_hop_acyclic(registry, source_name=source_name)
        source_rom_id = rom_supersessions.extract_embedded_rom_id(source)
    except rom_supersessions.SupersessionError as error:
        raise BuildError(f"{source_name}: {error}") from error

    entry = registry.get(source_rom_id)
    if entry is None:
        raise BuildError(
            f"{source_name}: source ROM {source_rom_id!r} has no declared "
            "supersession entry in defs/rom-supersessions.toml"
        )

    target_rom, detection = _resolve_supersession_target(source_rom_id, entry, rom, source_name)
    key32, bl_sha, boot_stored = _validate_supersession_source(
        source,
        source_rom_id,
        entry,
        source_name=source_name,
        discard_source_calibrations=discard_source_calibrations,
    )

    try:
        target = runtime_targets.load_runtime_target(target_rom)
    except runtime_targets.RuntimeTargetError as error:
        raise BuildError(str(error)) from error

    try:
        rom_supersessions.verify_source_image(
            entry,
            target.stock_image.data,
            source_name=f"{target_rom} stock target",
        )
    except rom_supersessions.SupersessionError as error:
        raise BuildError(str(error)) from error

    built_v3 = _call_facade_build_image(
        target.stock_image.data,
        rom=target_rom,
        profile=profile,
        source_name=f"{target_rom} stock",
    )
    spliced, spliced_verification = _verify_spliced_output(
        source, built_v3, target, entry, source_name=source_name
    )

    source_checksums = rom_checksums.ChecksumValues(
        sum16_a=int.from_bytes(source[0x8200:0x8202], "big"),
        sum16_b=int.from_bytes(source[0x20000:0x20002], "big"),
        extra=(("boot_sum16", boot_stored),),
    )
    supersession_meta: dict[str, object] = {
        "source_rom_id": source_rom_id,
        "target_rom_id": target_rom,
        "source_sha256": sha256(source),
        "bootloader_sha256": bl_sha,
        "bootloader_range": (
            f"0x{rom_supersessions.BOOTLOADER_HASH_START:04x}"
            f"..0x{rom_supersessions.BOOTLOADER_HASH_END:04x}"
        ),
        "key32_5fe0": f"0x{key32:08x}",
        "bootloader_preserved": True,
        "required_write_mode": "full",
        "discard_source_calibrations": bool(discard_source_calibrations),
        "target_stock_sha256": built_v3.source_sha256,
        "target_built_sha256": built_v3.output_sha256,
        "trim_scope": entry.trim_scope,
        "tcm_pairing_note": entry.tcm_pairing_note,
    }

    return replace(
        built_v3,
        data=spliced,
        detection=detection,
        source_sha256=sha256(source),
        output_sha256=sha256(spliced),
        output_md5=md5(spliced),
        source_checksums=source_checksums,
        output_checksums=spliced_verification.stored,
        retained_checksum_calculations=tuple(
            (field, getattr(spliced_verification.calculated, field))
            for field in spliced_verification.retained
        ),
        supersession=supersession_meta,
    )


def upgrade_image(
    source: bytes | bytearray,
    *,
    rom: str = AUTO_ROM,
    source_name: str = "<memory>",
    profile: Profile | None = None,
) -> BuildResult:
    """Compose the current runtime while preserving an existing calibration.

    Without ``profile`` the input must carry Rolling Launch settings that the
    current profile schema expresses. A ``profile`` states the Rolling Launch
    settings explicitly, as the settings of a historical endpoint have no
    current form; the CAN telemetry settings always come from the input."""
    from patches import (  # noqa: PLC0415
        apply_calibration,
        extract_calibration,
    )

    source = bytes(source)
    explicit = profile is not None
    try:
        extraction = extract_calibration.extract(source, rom=rom, source_name=source_name)
        selected = extraction.calibration.rom
        states = dict(extraction.calibration.source)
        if states["map_switching"] == extract_calibration.ABSENT:
            raise BuildError(
                "upgrade requires an existing runtime; build the stock image "
                "and apply its calibration instead"
            )
        if not explicit:
            if extraction.unexpressed or extraction.rolling is None:
                endpoint = states["rolling_launch"]
                raise BuildError(
                    f"Rolling Launch settings of endpoint {endpoint!r} have no "
                    f"profile schema {PROFILE_SCHEMA_VERSION} form; upgrade "
                    "with an explicit profile or with Rolling Launch disabled"
                )
            calibration = extraction.rolling
            name, scope, origin, digest = ("Preserved input settings", selected, source_name, None)
        else:
            if not isinstance(profile, Profile):
                raise BuildError("profile must be a build_rom.Profile")
            calibration = profile.calibration
            # The build refuses a profile of another ROM scope.
            name, scope, origin, digest = (
                profile.name,
                profile.rom,
                profile.source,
                profile.sha256,
            )
        target = runtime_targets.load_runtime_target(selected)
        default_cf = map_switching_cruise_free.CruiseFreeConfig()
        default_ee = map_switching_eeprom.EepromPersistenceConfig()
        ms_cfg = (
            profile.map_switching
            if profile is not None
            and (profile.map_switching_explicit or profile.map_switching != default_cf)
            else extraction.map_switching or default_cf
        )
        ee_cfg = (
            profile.map_switching_eeprom
            if profile is not None
            and (
                profile.map_switching_eeprom_explicit or profile.map_switching_eeprom != default_ee
            )
            else extraction.map_switching_eeprom or default_ee
        )
        default_ri = rotational_idle.Calibration()
        ri_cfg = (
            profile.rotational_idle
            if profile is not None
            and (profile.rotational_idle_explicit or profile.rotational_idle != default_ri)
            else extraction.rotational_idle or default_ri
        )
        default_lt = default_live_tuning_for_scope(selected)
        lt_overridden = profile is not None and (
            profile.live_tuning_explicit or profile.live_tuning != default_lt
        )
        lt_cfg = profile.live_tuning if lt_overridden else extraction.live_tuning or default_lt
        effective_profile = Profile(
            name=name,
            rom=scope,
            calibration=calibration,
            telemetry=extraction.telemetry or can_telemetry.default_configuration(),
            source=origin,
            sha256=digest,
            map_switching=ms_cfg,
            map_switching_eeprom=ee_cfg,
            rotational_idle=ri_cfg,
            live_tuning=lt_cfg,
            live_tuning_explicit=lt_overridden,
        )
        fresh = _call_facade_build_image(
            target.stock_image.data,
            rom=selected,
            profile=effective_profile,
            source_name=f"{selected} stock",
        )
        application = apply_calibration.apply(
            fresh.data, extraction.calibration, replace_settings=explicit
        )
        # calibration_file v1 pins [settings] to ("rolling_launch", "can_telemetry");
        # map_switching, EEPROM, rotational_idle, and live_tuning travel via Profile.
        if any(
            state != "matched" and not (explicit and component == "rolling_launch")
            for component, state in application.settings
        ):
            raise BuildError("upgrade settings do not match the extracted source")
        changed, permitted, checksum_changed = _validate_preservation(
            source,
            application.data,
            _component_offsets(
                target.map_layout,
                target.rolling_layout,
                target.telemetry_layout,
                target.checksum_layout,
                ri_layout=target.rotational_idle_layout,
                lt_layout=target.live_tuning_layout,
            ),
            target.checksum_layout,
        )
        checksums = rom_checksums.require_valid(source, target.checksum_layout, source_name)
    except (ValueError, runtime_targets.RuntimeTargetError) as error:
        raise BuildError(str(error)) from error
    efficiency = fresh.rolling_efficiency
    if target.rolling_layout is not None:
        # The application derives E again from the transferred F table.
        span = target.rolling_layout.efficiency
        efficiency = bytes(application.data[span.start : span.end])
    return replace(
        fresh,
        data=application.data,
        source_sha256=sha256(source),
        rolling_efficiency=efficiency,
        source_checksums=checksums.stored,
        output_sha256=sha256(application.data),
        output_md5=md5(application.data),
        output_checksums=rom_checksums.stored_values(application.data, target.checksum_layout),
        changed_bytes=changed,
        permitted_write_bytes=permitted,
        checksum_changed_bytes=checksum_changed,
        calibration_transfer={
            "source_runtime": dict(extraction.calibration.source[1:]),
            "settings": dict(application.settings),
            "elements": len(extraction.calibration.elements),
            "fresh_build_sha256": fresh.output_sha256,
        },
    )


def default_output_path(source: Path | str) -> Path:
    try:
        return apply_map_switching.default_output_path(source, "complete")
    except apply_map_switching.PatchError as error:
        raise BuildError(str(error)) from error


def _checksum_dict(values: rom_checksums.ChecksumValues | Mapping[str, int]) -> dict[str, int]:
    return dict(values.items())


def _runtime_configuration_data(result: BuildResult) -> dict[str, object]:
    launch_data = result.configuration
    telemetry_data = result.telemetry_configuration
    mailbox_record = result.telemetry_mailbox_record
    efficiency = result.rolling_efficiency
    ri_data = result.rotational_idle_configuration
    lt_data = result.live_tuning_configuration
    launch: dict[str, object] | None = None
    if launch_data:
        calibration = launch_control.Calibration.from_bytes(launch_data)
        settings = asdict(calibration) if calibration.is_valid() else None
        if settings is not None and isinstance(settings.get("magic"), (bytes, bytearray)):
            settings["magic"] = settings["magic"].decode("ascii")
        launch = {
            "configuration_hex": launch_data.hex(),
            "efficiency_hex": efficiency.hex(),
            "settings": settings,
        }
    telemetry: dict[str, object] | None = None
    if telemetry_data:
        telemetry = {
            "configuration_hex": telemetry_data.hex(),
            "mailbox_record_hex": mailbox_record.hex(),
            "settings": asdict(can_telemetry.Configuration.from_bytes(telemetry_data)),
        }
    payload: dict[str, object] = {"rolling_launch": launch, "can_telemetry": telemetry}
    if ri_data:
        ri_cal = rotational_idle.Calibration.from_bytes(ri_data)
        ri_settings = asdict(ri_cal) if ri_cal.is_valid() else None
        payload["rotational_idle"] = {
            "configuration_hex": ri_data.hex(),
            "settings": ri_settings,
        }
    if lt_data:
        lt_cfg = live_tuning.decode_config(lt_data)
        payload["live_tuning"] = {
            "build_fingerprint": lt_cfg.build_fingerprint,
            "pool_size": lt_cfg.pool_size,
            "max_slots": lt_cfg.max_slots,
            "scalar_count": lt_cfg.scalar_count,
            "cap_flags": lt_cfg.cap_flags,
        }
    return payload


def manifest_data(
    result: BuildResult,
    input_path: Path | str,
    output_path: Path | str,
) -> dict[str, object]:
    """Return the deterministic JSON manifest payload for one output."""
    calibration = result.profile.calibration
    stages: dict[str, object] = {
        "map_switching_sha256": result.map_stage_sha256,
        "rolling_launch_sha256": result.rolling_stage_sha256,
        "can_telemetry_sha256": (result.telemetry_stage_sha256 or result.output_sha256),
        **(
            {
                "rotational_idle_sha256": (
                    result.rotational_idle_stage_sha256 or result.output_sha256
                )
            }
            if result.rotational_idle_instruction_count > 0
            else {}
        ),
        **(
            {"live_tuning_sha256": result.output_sha256}
            if result.live_tuning_instruction_count > 0
            else {}
        ),
    }
    audit: dict[str, object] = {
        "changed_bytes": result.changed_bytes,
        "permitted_write_bytes": result.permitted_write_bytes,
        "checksum_changed_bytes": result.checksum_changed_bytes,
        "map_instruction_count": result.map_instruction_count,
        "rolling_instruction_count": result.rolling_instruction_count,
        "rolling_code_entry_count": result.rolling_code_entry_count,
        "telemetry_instruction_count": result.telemetry_instruction_count,
        "telemetry_code_entry_count": result.telemetry_code_entry_count,
        "diagnostic_count": result.diagnostic_count,
        **(
            {
                "rotational_idle_instruction_count": result.rotational_idle_instruction_count,
                "rotational_idle_code_entry_count": result.rotational_idle_code_entry_count,
                "rotational_idle_diagnostic_count": result.rotational_idle_diagnostic_count,
            }
            if result.rotational_idle_instruction_count > 0
            else {}
        ),
        **(
            {
                "live_tuning_instruction_count": result.live_tuning_instruction_count,
                "live_tuning_code_entry_count": result.live_tuning_code_entry_count,
            }
            if result.live_tuning_instruction_count > 0
            else {}
        ),
    }
    document: dict[str, object] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "series": result.series,
        "rom": result.rom,
        "detection": result.detection,
        "input": {
            "path": str(Path(input_path).resolve()),
            "sha256": result.source_sha256,
            "checksums": _checksum_dict(result.source_checksums),
        },
        "profile": {
            "name": result.profile.name,
            "rom": result.profile.rom,
            "source": result.profile.source,
            "sha256": result.profile.sha256,
            "launch_control_supported": result.rolling_instruction_count > 0,
            "stationary_enabled_maps": [
                index + 1
                for index in range(launch_control.SLOT_COUNT)
                if calibration.stationary_enabled_for(index)
            ],
            "rolling_enabled_maps": [
                index + 1
                for index in range(launch_control.SLOT_COUNT)
                if calibration.rolling_enabled_for(index)
            ],
            "configuration_hex": result.configuration.hex(),
            "can_telemetry": {
                "supported": result.telemetry_instruction_count > 0,
                "enabled": result.profile.telemetry.enabled,
                "can_id": result.profile.telemetry.can_id,
                "schema_crc16": can_telemetry_profile.load_manifest().schema_crc16,
                "tick_divisor": result.profile.telemetry.tick_divisor,
                "configuration_hex": result.telemetry_configuration.hex(),
                "mailbox_record_hex": result.telemetry_mailbox_record.hex(),
            },
        },
        "stages": stages,
        "output": {
            "path": str(Path(output_path).resolve()),
            "sha256": result.output_sha256,
            "md5": result.output_md5,
            "checksums": _checksum_dict(result.output_checksums),
            "hardware_status": "UNTESTED",
            "configuration": _runtime_configuration_data(result),
        },
        "audit": audit,
    }
    if result.calibration_transfer is not None:
        document["calibration_transfer"] = result.calibration_transfer
        if result.live_tuning_instruction_count > 0:
            stages["live_tuning_sha256"] = result.calibration_transfer["fresh_build_sha256"]
        elif result.rotational_idle_instruction_count > 0:
            stages["rotational_idle_sha256"] = result.calibration_transfer["fresh_build_sha256"]
        else:
            stages["can_telemetry_sha256"] = result.calibration_transfer["fresh_build_sha256"]
        stages["calibration_sha256"] = result.output_sha256
    if result.supersession is not None:
        document["supersession"] = result.supersession
        if result.live_tuning_instruction_count > 0:
            stages["live_tuning_sha256"] = result.supersession["target_built_sha256"]
        elif result.rotational_idle_instruction_count > 0:
            stages["rotational_idle_sha256"] = result.supersession["target_built_sha256"]
        else:
            stages["can_telemetry_sha256"] = result.supersession["target_built_sha256"]
        stages["supersession_splice_sha256"] = result.output_sha256
    if result.retained_checksum_calculations:
        audit["retained_checksums"] = {
            field: {"stored": getattr(result.output_checksums, field), "calculated": calculated}
            for field, calculated in result.retained_checksum_calculations
        }
    return document


def artifact_contents(
    result: BuildResult,
    input_path: Path | str,
    output_path: Path | str,
) -> dict[Path, bytes]:
    output_path = Path(output_path)
    sha_path = output_path.with_name(f"{output_path.name}.sha256")
    md5_path = output_path.with_name(f"{output_path.name}.md5")
    manifest_path = output_path.with_name(f"{output_path.name}.manifest.json")
    manifest = (
        json.dumps(
            manifest_data(result, input_path, output_path),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    return {
        output_path: result.data,
        sha_path: f"{result.output_sha256} *{output_path.name}\n".encode("ascii"),
        md5_path: f"{result.output_md5} *{output_path.name}\n".encode("ascii"),
        manifest_path: manifest.encode("utf-8"),
    }


def write_artifacts(
    result: BuildResult,
    input_path: Path | str,
    output_path: Path | str,
) -> tuple[Path, ...]:
    """Create all output artifacts exclusively or accept an identical set."""
    artifacts = artifact_contents(result, input_path, output_path)
    try:
        return apply_map_switching.publish_artifacts(artifacts, Path(output_path))
    except apply_map_switching.PatchError as error:
        raise BuildError(str(error)) from error


def _format_checksums(values: rom_checksums.ChecksumValues | Mapping[str, int]) -> str:
    return ",".join(f"{name}={value:#x}" for name, value in values.items())


def write_refresh_artifacts(
    source: bytes,
    data: bytes,
    report: preflash.ImageReport,
    input_path: Path,
    output_path: Path,
) -> tuple[str, tuple[Path, ...]]:
    """Publish refreshed image artifacts (.bin, .sha256, .md5, .manifest.json)."""
    digest = hashlib.sha256(data).hexdigest()
    md5_digest = hashlib.md5(data, usedforsecurity=False).hexdigest()
    manifest = {
        "schema_version": 1,
        "tool": "patches/build_rom.py --refresh-launch-control",
        "rom": report.rom,
        "input": str(input_path),
        "input_sha256": hashlib.sha256(source).hexdigest(),
        "output": str(output_path),
        "output_sha256": digest,
        "hardware_status": "UNTESTED",
    }
    artifacts = {
        output_path: data,
        Path(str(output_path) + ".sha256"): f"{digest} *{output_path.name}\n".encode(),
        Path(str(output_path) + ".md5"): f"{md5_digest} *{output_path.name}\n".encode(),
        Path(str(output_path) + ".manifest.json"): (json.dumps(manifest, indent=2) + "\n").encode(),
    }
    created = apply_map_switching.publish_artifacts(artifacts, output_path)
    return digest, created
