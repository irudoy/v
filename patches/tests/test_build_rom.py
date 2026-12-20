import ast
import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import pytest

from patches import build_rom
from patches import jk08a_checksums as checksums
from patches import launch_control
from patches import launch_control_layout
from patches import live_tuning
from patches import live_tuning_layout
from patches import map_switching_layout
from patches import can_telemetry
from patches import rom_checksums
from patches import rotational_idle_layout
from patches import runtime_targets
from tools import rom_homology
from tools import rom_supersessions


ROOT = Path(__file__).resolve().parents[2]
STOCK = (
    ROOT
    / "rom-images"
    / "23710-JK08A"
    / "1JK08A-20260726-stock.bin"
)


def profile_text(*, rom="JK08A", telemetry=None, live_tuning=None, **overrides):
    values = {
        "stationary_enabled_maps": "[1, 3]",
        "rolling_enabled_maps": "[1, 3]",
        "coolant_min": "10",
        "coolant_max": "220",
        "speed_frame_age_limit": "10",
        "stationary_max_speed": "30",
        "rolling_min_speed": "200",
        "rolling_max_speed": "1200",
        "min_rpm_native": "160",
        "stationary_min_pedal": "150",
        "rolling_min_pedal": "3",
        "stationary_trim_band_native": "32",
        "rpm_step_native": "8",
        "live_rpm_min_native": "200",
        "live_rpm_max_native": "560",
        "target_speed_offset": "-20",
        "window_width": "40",
        "window_top": "20",
        "u_rate_limit": "50",
        "integrator_limit": "500",
        "abort_above": "150",
        "abort_below": "100",
        "stationary_timeout_ticks": "488",
        "rolling_timeout_ticks": "781",
        "rearm_ticks": "98",
        "stationary_rpm_native": "360",
        "stationary_soft_width_native": "16",
        "rolling_ki": "3",
    }
    values.update(overrides)
    body = "\n".join(
        f"{key} = {value}" for key, value in values.items() if value is not None
    )
    result = (
        "schema_version = 5\n"
        f'rom = "{rom}"\n'
        'name = "hold-test"\n\n'
        "[launch_control]\n"
        f"{body}\n"
    )
    if telemetry is not None:
        result += "\n[can_telemetry]\n" + "\n".join(
            f"{key} = {value}" for key, value in telemetry.items()
        ) + "\n"
    if live_tuning is not None:
        result += "\n[live_tuning]\n" + "\n".join(
            f"{key} = {value}" for key, value in live_tuning.items()
        ) + "\n"
    return result


def parse(text):
    return build_rom.parse_profile(text.encode("utf-8"), "profile.toml")


def hold_slot(**fields):
    values = dict(
        stationary_rpm_native=360,
        stationary_soft_width_native=16,
        rolling_ki=3,
    )
    values.update(fields)
    return launch_control.Slot(**values)


class ProfileSchemaTest(unittest.TestCase):
    """Profile schema 5 and the derived efficiency table, without a build."""

    @classmethod
    def setUpClass(cls):
        cls.stock = STOCK.read_bytes()

    def test_slot_keys_take_scalars_or_per_map_values(self):
        profile = parse(profile_text(
            stationary_rpm_native="[240, 320, 400, 480, 560]",
            stationary_soft_width_native="[0, 16, 32, 0, 39]",
            rolling_ki="[0, 2, 4, 2, 0]",
            stationary_trim="[0, 10, 20, 30, 40]",
            rolling_trim="[40, 0, 7, 20, 0]",
            floor_command="[120, 110, 0, 120, 60]",
        ))
        slots = profile.calibration.slots
        self.assertEqual(
            [slot.stationary_rpm_native for slot in slots],
            [240, 320, 400, 480, 560],
        )
        self.assertEqual(
            [slot.stationary_soft_width_native for slot in slots],
            [0, 16, 32, 0, 39],
        )
        self.assertEqual([slot.rolling_ki for slot in slots], [0, 2, 4, 2, 0])
        self.assertEqual(
            [slot.stationary_trim for slot in slots], [0, 10, 20, 30, 40]
        )
        self.assertEqual(
            [slot.rolling_trim for slot in slots], [40, 0, 7, 20, 0]
        )
        self.assertEqual(
            [slot.floor_command for slot in slots], [120, 110, 0, 120, 60]
        )
        text = build_rom.profile_text("slots", "JK08A", profile.calibration)
        self.assertIn("stationary_soft_width_native = [0, 16, 32, 0, 39]", text)
        self.assertIn("stationary_trim = [0, 10, 20, 30, 40]", text)
        self.assertIn("rolling_trim = [40, 0, 7, 20, 0]", text)
        self.assertEqual(parse(text).calibration, profile.calibration)

    def test_optional_trims_and_floor_default_to_zero(self):
        profile = parse(profile_text())
        self.assertEqual(
            profile.calibration.slots, (hold_slot(),) * launch_control.SLOT_COUNT
        )

    def test_retired_and_old_schema_keys_are_refused(self):
        for key in ("mode", "max_trim", "launch_speed_threshold", "integral_gain"):
            with self.subTest(key=key):
                with self.assertRaisesRegex(build_rom.BuildError, "unexpected keys"):
                    parse(profile_text(**{key: "8"}))
        old = profile_text().replace("schema_version = 5", "schema_version = 4")
        with self.assertRaisesRegex(
            build_rom.BuildError, "unsupported profile schema 4"
        ):
            parse(old)

    def test_invalid_slot_values_name_the_map(self):
        cases = {
            # Stationary target must lie in [live_rpm_min_native, live_rpm_max_native].
            "stationary_rpm_native": ("[360, 160, 360, 360, 360]", "map 2"),
            # The soft-width zone must stay above min_rpm_native.
            "stationary_soft_width_native": ("[0, 0, 240, 0, 0]", "map 3"),
            "floor_command": ("[120, 120, 120, 120, 121]", "map 5"),
            "stationary_trim": ("[41, 0, 0, 0, 0]", "map 1"),
            "rolling_trim": ("[0, 41, 0, 0, 0]", "map 2"),
        }
        for key, (value, maps) in cases.items():
            with self.subTest(key=key):
                with self.assertRaisesRegex(
                    build_rom.BuildError, f"calibration is invalid in {maps}"
                ):
                    parse(profile_text(**{key: value}))
        for value in ("[1, 2]", "true", "[360, 360, 360, 360, 360.0]"):
            with self.subTest(value=value):
                with self.assertRaises(build_rom.BuildError):
                    parse(profile_text(stationary_rpm_native=value))

    def test_builtin_profile_is_the_disabled_record_of_every_family(self):
        for rom in (build_rom.ROM_SERIES, *(
            runtime_targets.load_runtime_target(item).family
            for item in runtime_targets.RELOCATED_ROMS
        )):
            with self.subTest(rom=rom):
                profile = build_rom.builtin_profile(rom)
                self.assertEqual(profile.name, build_rom.DISABLED_PROFILE_NAME)
                self.assertEqual(profile.calibration, launch_control.Calibration())
                self.assertTrue(profile.calibration.is_valid())
                self.assertEqual(profile.calibration.stationary_enable_mask, 0)
                self.assertEqual(profile.calibration.rolling_enable_mask, 0)

    def test_efficiency_table_derives_from_the_f_curve_of_the_image(self):
        axis = self.stock[
            build_rom.TRIM_AXIS_ADDRESS :
            build_rom.TRIM_AXIS_ADDRESS + build_rom.TRIM_POINTS
        ]
        values = self.stock[
            build_rom.TRIM_TABLE_ADDRESS :
            build_rom.TRIM_TABLE_ADDRESS + build_rom.TRIM_POINTS
        ]
        table = build_rom.efficiency_table(self.stock)
        self.assertEqual(
            table, launch_control.EfficiencyTable.from_curve(tuple(axis), tuple(values))
        )
        # F(20) = 45 on the axis; F(7) lies between F(6) = 4 and F(9) = 9.
        self.assertEqual(table.at(0), 1000)
        self.assertEqual(table.at(20), 824)
        self.assertEqual(table.at(7), 980)

        tuned = bytearray(self.stock)
        index = list(axis).index(20)
        tuned[build_rom.TRIM_TABLE_ADDRESS + index] += 1
        self.assertEqual(build_rom.efficiency_table(tuned).at(20), 820)

        layout = launch_control_layout.load_layout()
        data = bytearray(self.stock)
        written = build_rom.write_efficiency_table(data, layout, tuned)
        span = layout.efficiency
        self.assertEqual(written, frozenset(range(span.start, span.end)))
        self.assertEqual(
            bytes(data[span.start : span.end]),
            build_rom.efficiency_table(tuned).to_bytes(),
        )
        self.assertEqual(
            [offset for offset, pair in enumerate(zip(self.stock, data)) if pair[0] != pair[1]],
            [offset for offset in sorted(written) if self.stock[offset] != data[offset]],
        )

        broken = bytearray(self.stock)
        broken[build_rom.TRIM_AXIS_ADDRESS + 1] = 0
        with self.assertRaisesRegex(build_rom.BuildError, "axis"):
            build_rom.efficiency_table(broken)

    def test_live_tuning_profile_section_parses_validates_and_round_trips(self):
        default_lt = live_tuning.default_jk08a_config()
        default_profile = parse(profile_text())
        self.assertEqual(default_profile.live_tuning, default_lt)
        self.assertFalse(default_profile.live_tuning_explicit)
        self.assertNotIn(
            "[live_tuning]",
            build_rom.profile_text(
                "default", "JK08A", default_profile.calibration, live_tuning_cfg=default_lt
            ),
        )

        # Custom build_fingerprint derives a deterministic non-zero session_key.
        fp_only = parse(profile_text(live_tuning={"build_fingerprint": "0x12345678"}))
        self.assertTrue(fp_only.live_tuning_explicit)
        self.assertEqual(fp_only.live_tuning.build_fingerprint, 0x12345678)
        self.assertEqual(
            fp_only.live_tuning.session_key,
            live_tuning.derive_session_key(0x12345678),
        )

        # Custom build_fingerprint + session_key round-trips via profile_text.
        custom = parse(
            profile_text(
                live_tuning={
                    "build_fingerprint": "0x11223344",
                    "session_key": "0xCAFEBABE",
                }
            )
        )
        self.assertEqual(custom.live_tuning.build_fingerprint, 0x11223344)
        self.assertEqual(custom.live_tuning.session_key, 0xCAFEBABE)
        rendered = build_rom.profile_text(
            "lt-custom",
            "JK08A",
            custom.calibration,
            live_tuning_cfg=custom.live_tuning,
        )
        self.assertIn("[live_tuning]", rendered)
        self.assertIn("build_fingerprint = 0x11223344", rendered)
        self.assertIn("session_key = 0xCAFEBABE", rendered)
        self.assertEqual(parse(rendered).live_tuning, custom.live_tuning)

        # Fail-closed validation on unknown fields, zero key/fingerprint, bad types, out-of-range u32.
        invalid_cases = (
            ({"unknown_field": "1"}, "unsupported fields"),
            ({"session_key": "0"}, "session_key"),
            ({"build_fingerprint": "0"}, "build_fingerprint"),
            ({"session_key": "0x100000000"}, "session_key"),
            ({"build_fingerprint": "0x100000000"}, "fingerprint"),
            ({"session_key": "true"}, "expected an integer"),
            ({"build_fingerprint": '"abc"'}, "expected an integer"),
        )
        for section, pattern in invalid_cases:
            with self.subTest(section=section):
                with self.assertRaisesRegex(build_rom.BuildError, pattern):
                    parse(profile_text(live_tuning=section))

    def test_1me3b_live_tuning_profile_section_defaults_and_round_trips(self):
        default_lt = live_tuning.default_1me3b_config()
        default_profile = parse(profile_text(rom="1ME3B"))
        self.assertEqual(default_profile.live_tuning, default_lt)
        self.assertFalse(default_profile.live_tuning_explicit)
        self.assertNotIn(
            "[live_tuning]",
            build_rom.profile_text(
                "default-1me3b",
                "1ME3B",
                default_profile.calibration,
                live_tuning_cfg=default_lt,
            ),
        )

        custom = parse(
            profile_text(
                rom="1ME3B",
                live_tuning={
                    "build_fingerprint": "0x13572468",
                    "session_key": "0x2468ACE0",
                },
            )
        )
        self.assertTrue(custom.live_tuning_explicit)
        self.assertEqual(custom.live_tuning.pool_size, 16384)
        self.assertEqual(custom.live_tuning.allowed_windows, live_tuning.ME3B_ALLOWED_WINDOWS)
        self.assertEqual(custom.live_tuning.build_fingerprint, 0x13572468)
        self.assertEqual(custom.live_tuning.session_key, 0x2468ACE0)
        rendered = build_rom.profile_text(
            "lt-1me3b-custom",
            "1ME3B",
            custom.calibration,
            live_tuning_cfg=custom.live_tuning,
        )
        self.assertIn("[live_tuning]", rendered)
        self.assertIn("build_fingerprint = 0x13572468", rendered)
        self.assertEqual(parse(rendered).live_tuning, custom.live_tuning)


@pytest.mark.slow
class BuildRomTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = STOCK.read_bytes()
        cls.map_layout = map_switching_layout.load_layout()
        cls.base_result = build_rom.build_image(
            cls.stock, source_name="exact stock"
        )
        cls.family_images = rom_homology.load_images()
        cls.family_results = {
            rom: (
                cls.base_result
                if rom == "JK08A"
                else build_rom.build_image(
                    cls.family_images[rom].data,
                    source_name=f"exact {rom} stock",
                )
            )
            for rom in runtime_targets.EXACT_ROMS
        }
        cls.relocated_results = {
            rom: build_rom.build_image(
                cls.family_images[rom].data,
                source_name=f"exact {rom} stock",
            )
            for rom in runtime_targets.RELOCATED_ROMS
        }

    def test_auto_and_explicit_selection_build_identical_jk08a(self):
        explicit = build_rom.build_image(
            self.stock, rom="jk08a", source_name="explicit stock"
        )
        self.assertEqual(self.base_result.rom, "JK08A")
        self.assertEqual(self.base_result.detection, "auto")
        self.assertEqual(explicit.detection, "explicit")
        self.assertEqual(explicit.data, self.base_result.data)

    def test_auto_detection_does_not_use_filename(self):
        selected, detection = build_rom.select_rom(
            self.stock, build_rom.AUTO_ROM
        )
        self.assertEqual((selected, detection), ("JK08A", "auto"))

    def test_exact_family_builds_preserve_each_target_identity_and_calibration(self):
        launch_layout = launch_control_layout.load_layout()
        telemetry_layout = build_rom.can_telemetry_layout.load_layout()
        ri_layout = rotational_idle_layout.load_layout()
        lt_layout = live_tuning_layout.load_layout()
        component_offsets = build_rom._component_offsets(
            self.map_layout,
            launch_layout,
            telemetry_layout,
            ri_layout=ri_layout,
            lt_layout=lt_layout,
        )
        permitted = component_offsets | set(checksums.checksum_byte_offsets())
        output_hashes = set()

        self.assertEqual(
            build_rom.builtin_profile().rom,
            build_rom.ROM_SERIES,
        )
        for rom in runtime_targets.EXACT_ROMS:
            with self.subTest(rom=rom):
                source = self.family_images[rom].data
                result = self.family_results[rom]
                self.assertEqual(result.rom, rom)
                self.assertEqual(result.series, build_rom.ROM_SERIES)
                self.assertEqual(result.detection, build_rom.AUTO_ROM)
                self.assertEqual(
                    build_rom.select_rom(source),
                    (rom, build_rom.AUTO_ROM),
                )
                self.assertTrue(checksums.verify(result.data).valid)
                identity = slice(
                    map_switching_layout.COMPATIBLE_IDENTITY_START,
                    map_switching_layout.COMPATIBLE_IDENTITY_END,
                )
                self.assertEqual(result.data[identity], source[identity])
                changed = {
                    offset
                    for offset, (before, after) in enumerate(
                        zip(source, result.data)
                    )
                    if before != after
                }
                self.assertEqual(changed - permitted, set())
                for family in self.map_layout.families:
                    canonical = source[
                        family.canonical_address :
                        family.canonical_address + family.byte_length
                    ]
                    for address in family.copies:
                        self.assertEqual(
                            result.data[
                                address : address + family.byte_length
                            ],
                            canonical,
                        )
                output_hashes.add(result.output_sha256)
        self.assertEqual(len(output_hashes), len(runtime_targets.EXACT_ROMS))

    def test_relocated_family_builds_are_target_specific(self):
        output_hashes = set()
        for rom in runtime_targets.RELOCATED_ROMS:
            with self.subTest(rom=rom):
                source = self.family_images[rom].data
                target = runtime_targets.load_runtime_target(rom)
                result = self.relocated_results[rom]
                checksum_layout = target.checksum_layout
                component_offsets = build_rom._component_offsets(
                    target.map_layout,
                    target.rolling_layout,
                    target.telemetry_layout,
                    checksum_layout,
                    lt_layout=target.live_tuning_layout,
                )
                permitted = component_offsets | set(
                    rom_checksums.checksum_byte_offsets(checksum_layout)
                )

                self.assertEqual(result.rom, rom)
                self.assertEqual(result.series, target.family)
                self.assertEqual(result.detection, build_rom.AUTO_ROM)
                self.assertEqual(result.profile.rom, target.family)
                self.assertEqual(
                    result.profile.name, build_rom.DISABLED_PROFILE_NAME
                )
                self.assertEqual(build_rom.select_rom(source), (rom, "auto"))
                explicit = build_rom.build_image(
                    source, rom=rom.lower(), source_name=f"explicit {rom}"
                )
                self.assertEqual(explicit.detection, "explicit")
                self.assertEqual(explicit.data, result.data)
                self.assertTrue(
                    rom_checksums.verify(result.data, checksum_layout).valid
                )
                # The SH7059 layouts add the 30-instruction state-code
                # ignition adapter to the VQ37 map stage.
                self.assertEqual(
                    result.map_instruction_count,
                    2230
                    if rom in (
                        runtime_targets.SH7059_1ND_ROMS
                        + runtime_targets.SH7059_1ME3B_ROMS
                        + runtime_targets.SH7059_1EK7A_ROMS
                    )
                    else 2200
                    if rom in runtime_targets.VQ37_RUNTIME_ROMS
                    else 2216,
                )
                self.assertIsNone(target.rolling_layout)
                self.assertEqual(result.rolling_instruction_count, 0)
                self.assertIsNone(target.telemetry_layout)
                self.assertEqual(result.telemetry_instruction_count, 0)
                if rom in runtime_targets.SH7059_1ME3B_ROMS:
                    self.assertIsNotNone(target.live_tuning_layout)
                    self.assertTrue(target.live_tuning_layout.standalone_can)
                    self.assertEqual(result.live_tuning_instruction_count, 2134)
                else:
                    self.assertIsNone(target.live_tuning_layout)
                    self.assertEqual(result.live_tuning_instruction_count, 0)
                self.assertEqual(
                    target.map_layout.variant,
                    (
                        (
                            "sh7059-1nd"
                            if rom in runtime_targets.SH7059_1ND_ROMS
                            else "sh7059-1me3b"
                            if rom in runtime_targets.SH7059_1ME3B_ROMS
                            else "sh7059-1ek7a"
                            if rom in runtime_targets.SH7059_1EK7A_ROMS
                            else "sh7058-jk78"
                        )
                        if rom in runtime_targets.VQ37_RUNTIME_ROMS
                        else "dual-cvtc"
                    ),
                )

                changed = {
                    offset
                    for offset, pair in enumerate(zip(source, result.data))
                    if pair[0] != pair[1]
                }
                self.assertEqual(changed - permitted, set())
                identity = slice(
                    map_switching_layout.COMPATIBLE_IDENTITY_START,
                    map_switching_layout.COMPATIBLE_IDENTITY_END,
                )
                self.assertEqual(result.data[identity], source[identity])
                for family in target.map_layout.families:
                    canonical = source[
                        family.canonical_address :
                        family.canonical_address + family.byte_length
                    ]
                    for address in family.copies:
                        self.assertEqual(
                            result.data[address : address + family.byte_length],
                            canonical,
                        )
                output_hashes.add(result.output_sha256)
        self.assertEqual(len(output_hashes), len(runtime_targets.RELOCATED_ROMS))

    def test_1ek7a_manifest_reports_the_retained_checksum_reference(self):
        result = self.relocated_results["1EK7A"]
        manifest = build_rom.manifest_data(result, "stock.bin", "output.bin")
        self.assertEqual(manifest["output"]["checksums"]["vector_sum16"], 0x7C56)
        self.assertEqual(manifest["audit"]["retained_checksums"], {
            "vector_sum16": {"stored": 0x7C56, "calculated": 0x73DA}
        })

    def test_a_relocated_target_refuses_a_profile_that_enables_rolling_launch(self):
        pairs = (
            (runtime_targets.RELOCATED_8MFK_FAMILY, "JK00C"),
            (runtime_targets.SH7059_1ND_FAMILY, "1ND0A"),
            (runtime_targets.SH7058_JK78C_FAMILY, "JK78C"),
        )
        for family, rom in pairs:
            with self.subTest(rom=rom):
                profile = replace(
                    build_rom.builtin_profile(family),
                    calibration=parse(profile_text()).calibration,
                )
                source = self.family_images[rom].data
                with self.assertRaisesRegex(
                    build_rom.BuildError, "Launch Control is unsupported"
                ):
                    build_rom.build_image(source, profile=profile)

    def test_a_relocated_target_refuses_non_default_live_tuning_settings(self):
        custom_lt = live_tuning.default_jk08a_config(
            build_fingerprint=0x22334455, session_key=0x66778899
        )
        default_lt = live_tuning.default_jk08a_config()
        pairs = (
            (runtime_targets.RELOCATED_8MFK_FAMILY, "JK00C"),
            (runtime_targets.SH7059_1ND_FAMILY, "1ND0A"),
            (runtime_targets.SH7058_JK78C_FAMILY, "JK78C"),
        )
        for family, rom in pairs:
            for label, cfg in (("custom", custom_lt), ("explicit-default", default_lt)):
                with self.subTest(rom=rom, case=label):
                    profile = replace(
                        build_rom.builtin_profile(family),
                        live_tuning=cfg,
                        live_tuning_explicit=True,
                    )
                    source = self.family_images[rom].data
                    with self.assertRaisesRegex(
                        build_rom.BuildError,
                        "Live Tuning settings are not supported on this ROM",
                    ):
                        build_rom.build_image(source, profile=profile)

    def test_jk08a_build_installs_live_tuning_5th_layer(self):
        result = self.base_result
        self.assertEqual(result.live_tuning_instruction_count, 1932)
        self.assertEqual(result.live_tuning_code_entry_count, 27)
        self.assertEqual(
            result.live_tuning_configuration,
            live_tuning.encode_config(live_tuning.default_jk08a_config()),
        )
        self.assertNotEqual(result.rotational_idle_stage_sha256, result.output_sha256)
        manifest = build_rom.manifest_data(result, "stock.bin", "output.bin")
        self.assertEqual(
            manifest["stages"]["rotational_idle_sha256"],
            result.rotational_idle_stage_sha256,
        )
        self.assertEqual(
            manifest["stages"]["live_tuning_sha256"],
            result.output_sha256,
        )
        self.assertEqual(manifest["audit"]["live_tuning_instruction_count"], 1932)
        self.assertEqual(manifest["audit"]["live_tuning_code_entry_count"], 27)
        lt_summary = manifest["output"]["configuration"]["live_tuning"]
        default_lt = live_tuning.default_jk08a_config()
        self.assertEqual(
            lt_summary,
            {
                "build_fingerprint": default_lt.build_fingerprint,
                "pool_size": default_lt.pool_size,
                "max_slots": default_lt.max_slots,
                "scalar_count": default_lt.scalar_count,
                "cap_flags": default_lt.cap_flags,
            },
        )
        self.assertNotIn("session_key", lt_summary)

    def test_1me3b_build_installs_standalone_live_tuning_2nd_layer_and_upgrades_mscf(self):
        result = self.relocated_results["1ME3B"]
        self.assertEqual(result.live_tuning_instruction_count, 2134)
        self.assertEqual(result.live_tuning_code_entry_count, 51)
        self.assertEqual(
            result.live_tuning_configuration,
            live_tuning.encode_config(live_tuning.default_1me3b_config()),
        )
        self.assertNotEqual(result.map_stage_sha256, result.output_sha256)
        manifest = build_rom.manifest_data(result, "stock.bin", "output.bin")
        self.assertEqual(
            manifest["stages"]["live_tuning_sha256"],
            result.output_sha256,
        )
        self.assertEqual(manifest["audit"]["live_tuning_instruction_count"], 2134)
        self.assertEqual(manifest["audit"]["live_tuning_code_entry_count"], 51)
        lt_summary = manifest["output"]["configuration"]["live_tuning"]
        default_lt = live_tuning.default_1me3b_config()
        self.assertEqual(
            lt_summary,
            {
                "build_fingerprint": default_lt.build_fingerprint,
                "pool_size": default_lt.pool_size,
                "max_slots": default_lt.max_slots,
                "scalar_count": default_lt.scalar_count,
                "cap_flags": default_lt.cap_flags,
            },
        )
        self.assertNotIn("session_key", lt_summary)

        # Reject a JK08A LTCF structural config on 1ME3B.
        wrong_lt_profile = replace(
            build_rom.builtin_profile("1ME3B"),
            live_tuning=live_tuning.default_jk08a_config(),
            live_tuning_explicit=True,
        )
        with self.assertRaisesRegex(build_rom.BuildError, "1ME3B contract"):
            build_rom.build_image(
                self.family_images["1ME3B"].data,
                rom="1ME3B",
                profile=wrong_lt_profile,
            )

        # Upgrade a calibrated 1-layer (MSCF-only) 1ME3B image into 2-layer MSCF -> LT.
        from patches import runtime_endpoints

        target_1me3b = runtime_targets.load_runtime_target("1ME3B")
        mscf_only = bytearray(
            runtime_endpoints.strip_live_tuning_endpoint(
                result.data,
                target_1me3b.live_tuning_layout,
                "current",
                target_1me3b.checksum_layout,
            )
        )
        cal_addr = target_1me3b.map_layout.families[0].canonical_address
        mscf_only[cal_addr] ^= 0x05
        mscf_only = bytes(
            rom_checksums.recalculate(mscf_only, target_1me3b.checksum_layout)
        )
        upgraded = build_rom.upgrade_image(mscf_only, rom="1ME3B")
        self.assertEqual(upgraded.data[cal_addr], mscf_only[cal_addr])
        self.assertEqual(upgraded.live_tuning_instruction_count, 2134)
        self.assertEqual(
            runtime_endpoints.classify_runtime(
                upgraded.data, target_1me3b, "upgraded 1ME3B"
            ).live_tuning,
            "current",
        )

    def test_unknown_identity_and_unsupported_rom_are_rejected(self):
        wrong_identity = bytearray(self.stock)
        wrong_identity[
            map_switching_layout.COMPATIBLE_IDENTITY_START
        ] ^= 1
        with self.assertRaisesRegex(
            build_rom.BuildError, "could not be detected"
        ):
            build_rom.select_rom(wrong_identity)
        with self.assertRaisesRegex(
            build_rom.BuildError, "unsupported ROM selector"
        ):
            build_rom.select_rom(self.stock, "NOT-A-ROM")

    def test_explicit_series_still_requires_matching_identity(self):
        wrong_identity = bytearray(self.stock)
        wrong_identity[
            map_switching_layout.COMPATIBLE_IDENTITY_START
        ] ^= 1
        wrong_identity = checksums.recalculate(wrong_identity)
        with self.assertRaisesRegex(
            build_rom.BuildError, "is not the registered JK08A stock image"
        ):
            build_rom.build_image(wrong_identity, rom="JK08A")

    def test_complete_output_is_checksum_valid_and_closed(self):
        result = self.base_result
        self.assertTrue(checksums.verify(result.data).valid)
        map_layout = map_switching_layout.load_layout()
        launch_layout = launch_control_layout.load_layout()
        telemetry_layout = build_rom.can_telemetry_layout.load_layout()
        ri_layout = rotational_idle_layout.load_layout()
        lt_layout = live_tuning_layout.load_layout()
        permitted = build_rom._component_offsets(
            map_layout,
            launch_layout,
            telemetry_layout,
            ri_layout=ri_layout,
            lt_layout=lt_layout,
        ) | set(checksums.checksum_byte_offsets())
        changed = {
            offset
            for offset, (before, after) in enumerate(
                zip(self.stock, result.data)
            )
            if before != after
        }
        self.assertEqual(changed - permitted, set())
        self.assertEqual(result.changed_bytes, len(changed))
        self.assertEqual(result.permitted_write_bytes, len(permitted))

    def test_every_input_other_than_the_stock_image_is_refused(self):
        images = {**self.family_results, **self.relocated_results}
        for rom, result in images.items():
            target = runtime_targets.load_runtime_target(rom)
            calibrated = bytearray(target.stock_image.data)
            calibrated[target.map_layout.families[0].canonical_address] ^= 1
            corrupt = bytearray(result.data)
            if target.rolling_layout is not None:
                record = target.rolling_layout.configuration
                corrupt[record.start] ^= 0xA5
            elif target.telemetry_layout is not None:
                record = target.telemetry_layout.configuration
                corrupt[record.start] ^= 0xA5
            else:
                corrupt[target.map_layout.cruise_free.config.start] ^= 0xA5
            cases = {
                "built image": result.data,
                "calibrated stock": rom_checksums.recalculate(
                    bytearray(calibrated), target.checksum_layout
                ),
                "corrupt runtime record": rom_checksums.recalculate(
                    corrupt, target.checksum_layout
                ),
                "invalid checksum": calibrated,
            }
            for name, source in cases.items():
                with self.subTest(rom=rom, case=name), mock.patch.object(
                    build_rom.apply_map_switching, "patch_image"
                ) as compose:
                    with self.assertRaisesRegex(
                        build_rom.BuildError,
                        f"input is not the registered {rom} stock image",
                    ):
                        build_rom.build_image(bytes(source), source_name=name)
                    compose.assert_not_called()

    def test_cli_refuses_a_built_image_before_writing_any_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "input.bin"
            output_path = Path(directory) / "output.bin"
            input_path.write_bytes(self.base_result.data)
            error = io.StringIO()
            with contextlib.redirect_stderr(error), self.assertRaises(SystemExit) as stopped:
                build_rom.main([str(input_path), "--output", str(output_path)])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("is not the registered JK08A stock image", error.getvalue())
            self.assertIn("make rom-extract", error.getvalue())
            self.assertEqual(list(Path(directory).iterdir()), [input_path])

    def test_strict_profile_enables_hold_mode_and_controller_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.toml"
            path.write_text(profile_text(), encoding="utf-8")
            profile = build_rom.load_profile(path)
        self.assertEqual(profile.calibration.stationary_enable_mask, 0x05)
        self.assertEqual(profile.calibration.rolling_enable_mask, 0x05)
        self.assertEqual(profile.calibration.target_speed_offset, -20)
        self.assertEqual(
            profile.calibration.slots, (hold_slot(),) * launch_control.SLOT_COUNT
        )
        result = build_rom.build_image(self.stock, profile=profile)
        self.assertEqual(
            result.configuration, profile.calibration.to_bytes()
        )

    def test_build_writes_the_record_and_the_efficiency_table_of_the_source(self):
        profile = parse(profile_text(
            stationary_trim="[0, 0, 0, 20, 7]",
            rolling_trim="[7, 20, 0, 0, 0]",
            floor_command="120",
        ))
        result = build_rom.build_image(self.stock, profile=profile)
        self.assertEqual(result.configuration, profile.calibration.to_bytes())
        span = launch_control_layout.load_layout().efficiency
        expected = build_rom.efficiency_table(self.stock).to_bytes()
        self.assertEqual(result.data[span.start : span.end], expected)
        self.assertEqual(result.rolling_efficiency, expected)
        # The disabled build derives the same table: E depends on F only.
        self.assertEqual(self.base_result.rolling_efficiency, expected)

    def test_profile_can_enable_configurable_can_telemetry(self):
        telemetry_values = {
            "enabled": "true",
            "can_id": "0x6B0",
            "tick_divisor": "5",
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.toml"
            path.write_text(
                profile_text(telemetry=telemetry_values),
                encoding="utf-8",
            )
            profile = build_rom.load_profile(path)
        self.assertEqual(
            profile.telemetry,
            can_telemetry.Configuration(True, 0x6B0, 5),
        )
        result = build_rom.build_image(self.stock, profile=profile)
        self.assertEqual(
            result.telemetry_configuration, profile.telemetry.to_bytes()
        )
        self.assertEqual(
            result.telemetry_mailbox_record,
            profile.telemetry.mailbox_record(),
        )
        self.assertTrue(checksums.verify(result.data).valid)

    def test_builtin_profile_installs_disabled_telemetry(self):
        result = self.base_result
        self.assertFalse(result.profile.telemetry.enabled)
        self.assertEqual(
            result.telemetry_mailbox_record,
            result.profile.telemetry.mailbox_record(),
        )
        layout = build_rom.can_telemetry_layout.load_layout()
        self.assertTrue(all(
            result.data[unit.span.start : unit.span.end]
            != bytes([0xFF]) * unit.span.size
            for unit in layout.assembly_units
            if unit.key != "tables"
        ))

    def test_profile_accepts_rolling_min_speed_equal_to_stationary_max(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.toml"
            path.write_text(
                profile_text(rolling_min_speed="30"), encoding="utf-8"
            )
            profile = build_rom.load_profile(path)
        self.assertEqual(profile.calibration.rolling_min_speed, 30)
        result = build_rom.build_image(self.stock, profile=profile)
        self.assertEqual(
            result.configuration, profile.calibration.to_bytes()
        )

    def test_profile_rom_must_match_selected_series(self):
        profile = replace(build_rom.builtin_profile(), rom="JK03A")
        with self.assertRaisesRegex(build_rom.BuildError, "does not match"):
            build_rom.build_image(self.stock, profile=profile)

    def test_profile_rejects_extra_fields_and_invalid_calibration(self):
        with tempfile.TemporaryDirectory() as directory:
            extra = Path(directory) / "extra.toml"
            extra.write_text(
                profile_text() + "unexpected = 1\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(build_rom.BuildError, "unexpected keys"):
                build_rom.load_profile(extra)

            invalid = Path(directory) / "invalid.toml"
            invalid.write_text(
                profile_text(window_width="0"), encoding="utf-8"
            )
            with self.assertRaisesRegex(
                build_rom.BuildError, "calibration is invalid"
            ):
                build_rom.load_profile(invalid)

    def test_production_entry_point_imports_no_historical_overlay_builder(self):
        source = (ROOT / "patches" / "build_rom.py").read_text(
            encoding="utf-8"
        )
        tree = ast.parse(source)
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.extend(alias.name for alias in node.names)
        self.assertFalse(
            any(name.startswith("build_map_switching_") for name in imports)
        )


class BuildArtifactsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = STOCK.read_bytes()
        cls.base_result = build_rom.build_image(cls.stock, source_name="artifact fixture")

    def test_artifact_set_is_complete_idempotent_and_non_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "source.bin"
            output_path = Path(directory) / "result.bin"
            input_path.write_bytes(self.stock)
            created = build_rom.write_artifacts(
                self.base_result, input_path, output_path
            )
            self.assertEqual(len(created), 4)
            self.assertEqual(
                build_rom.write_artifacts(
                    self.base_result, input_path, output_path
                ),
                (),
            )
            self.assertEqual(output_path.read_bytes(), self.base_result.data)
            manifest_path = Path(f"{output_path}.manifest.json")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema_version"], build_rom.MANIFEST_SCHEMA_VERSION)
            self.assertEqual(manifest["series"], build_rom.ROM_SERIES)
            self.assertEqual(manifest["rom"], "JK08A")
            self.assertEqual(
                set(manifest["input"]), {"path", "sha256", "checksums"}
            )
            launch = manifest["output"]["configuration"]["rolling_launch"]
            self.assertEqual(
                launch["configuration_hex"], self.base_result.configuration.hex()
            )
            self.assertEqual(
                launch["efficiency_hex"], self.base_result.rolling_efficiency.hex()
            )
            self.assertEqual(
                manifest["output"]["hardware_status"], "UNTESTED"
            )
            self.assertEqual(
                manifest["output"]["sha256"],
                self.base_result.output_sha256,
            )
            self.assertEqual(
                manifest["stages"]["live_tuning_sha256"],
                self.base_result.output_sha256,
            )
            self.assertEqual(
                manifest["stages"]["rotational_idle_sha256"],
                self.base_result.rotational_idle_stage_sha256,
            )
            self.assertNotIn(
                "session_key",
                manifest["output"]["configuration"]["live_tuning"],
            )

            Path(f"{output_path}.sha256").write_text(
                "different\n", encoding="ascii"
            )
            with self.assertRaisesRegex(
                build_rom.BuildError, "artifact differs"
            ):
                build_rom.write_artifacts(
                    self.base_result, input_path, output_path
                )

    def test_default_output_path_is_adjacent_and_non_destructive(self):
        self.assertEqual(
            build_rom.default_output_path(Path("/tmp/input.bin")),
            Path("/tmp/input-complete.bin"),
        )

    def test_all_sidecars_are_complete_before_rom_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "image.bin"
            artifacts = build_rom.artifact_contents(self.base_result, STOCK, output)
            link = os.link

            def publish(source, destination):
                self.assertFalse(output.exists())
                if destination == output:
                    for path, content in artifacts.items():
                        if path != output:
                            self.assertEqual(path.read_bytes(), content)
                    self.assertEqual(source.read_bytes(), self.base_result.data)
                link(source, destination)

            with mock.patch.object(build_rom.apply_map_switching.os, "link", side_effect=publish):
                created = build_rom.write_artifacts(self.base_result, STOCK, output)
            self.assertEqual(set(created), set(artifacts))
            self.assertEqual(list(Path(directory).glob(".*.tmp")), [])

    def test_manifest_staging_failure_leaves_no_published_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "image.bin"
            fsync = os.fsync
            calls = 0

            def sync(fd):
                nonlocal calls
                calls += 1
                if calls == 4:
                    raise OSError("injected manifest staging failure")
                fsync(fd)

            with mock.patch.object(build_rom.apply_map_switching.os, "fsync", side_effect=sync):
                with self.assertRaisesRegex(OSError, "manifest staging failure"):
                    build_rom.write_artifacts(self.base_result, STOCK, output)
            self.assertEqual(list(Path(directory).iterdir()), [])
            self.assertEqual(len(build_rom.write_artifacts(self.base_result, STOCK, output)), 4)

    def test_failure_or_interruption_between_sidecars_allows_retry(self):
        for failure in (OSError, KeyboardInterrupt):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "image.bin"
                artifacts = build_rom.artifact_contents(self.base_result, STOCK, output)
                digest = Path(f"{output}.sha256")
                digest.write_bytes(artifacts[digest])
                manifest = Path(f"{output}.manifest.json")
                link = os.link

                def publish(source, destination):
                    if destination == manifest:
                        raise failure("injected publication failure")
                    link(source, destination)

                with mock.patch.object(build_rom.apply_map_switching.os, "link", side_effect=publish):
                    with self.assertRaises(failure):
                        build_rom.write_artifacts(self.base_result, STOCK, output)
                remaining = {digest}
                if failure is KeyboardInterrupt:
                    remaining.add(Path(f"{output}.md5"))
                self.assertEqual(set(Path(directory).iterdir()), remaining)
                for path in remaining:
                    self.assertEqual(path.read_bytes(), artifacts[path])
                created = build_rom.write_artifacts(self.base_result, STOCK, output)
                self.assertEqual(set(created), set(artifacts) - remaining)

    def test_relative_and_absolute_paths_accept_the_same_artifact_set(self):
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "source.bin"
            output_path = Path(directory) / "image.bin"
            input_path.write_bytes(self.stock)
            relative_input = Path(os.path.relpath(input_path))
            relative_output = Path(os.path.relpath(output_path))
            self.assertEqual(
                len(build_rom.write_artifacts(self.base_result, relative_input, relative_output)), 4
            )
            self.assertEqual(
                build_rom.write_artifacts(self.base_result, input_path, output_path), ()
            )
            manifest = json.loads(Path(f"{output_path}.manifest.json").read_bytes())
            self.assertEqual(manifest["input"]["path"], str(input_path.resolve()))
            self.assertEqual(manifest["output"]["path"], str(output_path.resolve()))

    def test_stock_input_requires_explicit_output_but_allows_verify_only(self):
        with mock.patch.object(build_rom, "build_image", return_value=self.base_result):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with mock.patch.object(build_rom, "write_artifacts") as write:
                    with self.assertRaises(SystemExit) as stopped:
                        build_rom.main([str(STOCK)])
                    self.assertEqual(stopped.exception.code, 2)
                    write.assert_not_called()
                    self.assertEqual(build_rom.main([str(STOCK), "--verify-only"]), 0)
                    write.assert_not_called()


class SupersessionBuildTest(unittest.TestCase):
    """Fail-closed ROM supersession (--allow-supersession) splice, checksums, and guards."""

    @classmethod
    def setUpClass(cls):
        cls.images = rom_homology.load_images()
        cls.jk08a = cls.images["JK08A"].data
        cls.ek7a = cls.images["1EK7A"].data
        cls.jk00c = cls.images["JK00C"].data
        cls.jk00d = cls.images["JK00D"].data

    @staticmethod
    def _synthetic_unregistered_v2(base_stock: bytes, source_id: str, stamp_xor: int = 0x5A) -> bytes:
        """Create a synthetic unregistered v2 backup sharing [0x0000..0x6EFE) with distinct [0x7000..0x702F] stamp."""
        raw = bytearray(base_stock)
        # Distinct HIEOLPG/low-ROM stamp outside [0x0000..0x6EFE)
        raw[0x7010] ^= stamp_xor
        tag = f"1{source_id}00000".encode("ascii")
        raw[0x8204:0x820F] = tag
        raw[0x820F:0x821A] = tag
        # Modify calibration byte so v2 differs from v3 above 0x8200
        raw[0x8500] ^= 0x11
        return bytes(raw)

    def test_unregistered_v2_to_jk08a_splice_manifest_and_fail_closed_guards(self):
        v2 = self._synthetic_unregistered_v2(self.jk08a, "JK99A")
        bl_sha = rom_supersessions.bootloader_sha256(self.jk08a)
        k32 = rom_supersessions.key32_5fe0(self.jk08a)
        registry = {
            "JK99A": rom_supersessions.Supersession(
                source="JK99A",
                target="JK08A",
                mcu="SH7058",
                flash_size=0x100000,
                required_key32=(k32,),
                allowed_bootloader_sha256=(bl_sha,),
                trim_scope="V36 synthetic test trim",
                evidence="Synthetic unit test",
                tcm_pairing_note="No TCM update required",
            )
        }

        # Without --allow-supersession, build_image remains strictly fail-closed.
        with self.assertRaises(build_rom.BuildError):
            build_rom.build_image(v2, source_name="v2-backup.bin")

        # Unregistered source requires explicit --discard-source-calibrations.
        with self.assertRaisesRegex(build_rom.BuildError, "--discard-source-calibrations"):
            build_rom.build_superseded_image(
                v2, source_name="v2-backup.bin", supersessions=registry
            )

        # Unregistered source not present in supersessions is rejected.
        with self.assertRaisesRegex(build_rom.BuildError, "no declared supersession"):
            build_rom.build_superseded_image(
                v2,
                source_name="v2-backup.bin",
                discard_source_calibrations=True,
                supersessions={},
            )

        # Wrong explicit --rom selector is rejected.
        with self.assertRaisesRegex(build_rom.BuildError, "targets JK08A, not JK00D"):
            build_rom.build_superseded_image(
                v2,
                rom="JK00D",
                source_name="v2-backup.bin",
                discard_source_calibrations=True,
                supersessions=registry,
            )

        # Happy path: builds on stock JK08A and splices v2[:0x8200] + built_v3[0x8200:].
        result = build_rom.build_superseded_image(
            v2,
            source_name="v2-backup.bin",
            discard_source_calibrations=True,
            supersessions=registry,
        )
        built_v3 = build_rom.build_image(self.jk08a, rom="JK08A", source_name="JK08A stock")
        self.assertEqual(result.rom, "JK08A")
        self.assertEqual(result.detection, "supersession-auto")
        self.assertEqual(result.data[:0x8200], v2[:0x8200])
        self.assertNotEqual(result.data[:0x8200], self.jk08a[:0x8200])
        self.assertEqual(result.data[0x8200:], built_v3.data[0x8200:])

        manifest = build_rom.manifest_data(result, Path("/tmp/v2.bin"), Path("/tmp/v3.bin"))
        self.assertIn("supersession", manifest)
        sup = manifest["supersession"]
        self.assertEqual(sup["source_rom_id"], "JK99A")
        self.assertEqual(sup["target_rom_id"], "JK08A")
        self.assertEqual(sup["source_sha256"], build_rom.sha256(v2))
        self.assertEqual(sup["bootloader_sha256"], bl_sha)
        self.assertTrue(sup["bootloader_preserved"])
        self.assertEqual(sup["required_write_mode"], "full")
        self.assertTrue(sup["discard_source_calibrations"])
        self.assertEqual(manifest["stages"]["supersession_splice_sha256"], result.output_sha256)

    def test_build_stock_prefix_rebind_for_1ek7a_retained_vector_sum16(self):
        v2 = self._synthetic_unregistered_v2(self.ek7a, "1EK9A", stamp_xor=0xA5)
        bl_sha = rom_supersessions.bootloader_sha256(self.ek7a)
        k32 = rom_supersessions.key32_5fe0(self.ek7a)
        registry = {
            "1EK9A": rom_supersessions.Supersession(
                source="1EK9A",
                target="1EK7A",
                mcu="SH7059",
                flash_size=0x180000,
                required_key32=(k32,),
                allowed_bootloader_sha256=(bl_sha,),
                trim_scope="Z34 13MY 6MT test trim",
                evidence="Synthetic 2FZ35YN21 prefix test",
            )
        }
        # Confirm v2's [:0x8200] prefix SHA-256 differs from stock 1EK7A's pinned build_stock_prefix.
        target = runtime_targets.load_runtime_target("1EK7A")
        self.assertIsNotNone(target.checksum_layout.build_stock_prefix)
        self.assertNotEqual(
            build_rom.sha256(v2[:0x8200]),
            target.checksum_layout.build_stock_prefix.sha256,
        )

        result = build_rom.build_superseded_image(
            v2,
            rom="1EK7A",
            source_name="1ek9a-backup.bin",
            discard_source_calibrations=True,
            supersessions=registry,
        )
        self.assertEqual(result.rom, "1EK7A")
        self.assertEqual(result.detection, "supersession-explicit")
        self.assertEqual(result.data[:0x8200], v2[:0x8200])
        self.assertEqual(
            dict(result.retained_checksum_calculations).keys(), {"vector_sum16"}
        )

    def test_bootloader_key32_boot_sum16_and_runtime_magic_rejections(self):
        bl_sha = rom_supersessions.bootloader_sha256(self.jk00d)
        k32 = rom_supersessions.key32_5fe0(self.jk00d)
        registry = {
            "JK00C": rom_supersessions.Supersession(
                source="JK00C",
                target="JK00D",
                mcu="SH7058",
                flash_size=0x100000,
                required_key32=(k32,),
                allowed_bootloader_sha256=(bl_sha,),
                trim_scope="V36 350GT test",
                evidence="Tracked JK00C/JK00D pair",
            )
        }

        # Registered unmodified stock JK00C -> JK00D succeeds without --discard-source-calibrations.
        clean = build_rom.build_superseded_image(
            self.jk00c, source_name="jk00c-stock.bin", supersessions=registry
        )
        self.assertEqual(clean.data[:0x8200], self.jk00c[:0x8200])
        self.assertFalse(clean.supersession["discard_source_calibrations"])

        # Modified calibration in registered source fails without --discard-source-calibrations.
        tuned_v2 = bytearray(self.jk00c)
        tuned_v2[0x8500] ^= 0xFF
        with self.assertRaisesRegex(build_rom.BuildError, "differs from registered stock"):
            build_rom.build_superseded_image(
                bytes(tuned_v2), source_name="jk00c-tuned.bin", supersessions=registry
            )

        # Runtime magic headers (MSCF, MSPE) fail without --discard-source-calibrations.
        for magic in (b"MSCF", b"MSPE"):
            with self.subTest(magic=magic):
                with_magic = bytearray(self.jk00c)
                with_magic[0xD6800:0xD6804] = magic
                with self.assertRaisesRegex(build_rom.BuildError, magic.decode("ascii")):
                    build_rom.build_superseded_image(
                        bytes(with_magic), source_name="jk00c-magic.bin", supersessions=registry
                    )

        # Half-corrupted embedded ROM ID (Copy 2 != Copy 1) fails closed.
        half_corrupt = bytearray(self.jk00c)
        half_corrupt[0x820F:0x821A] = b"1JK00D00000"
        with self.assertRaisesRegex(build_rom.BuildError, "copy mismatch"):
            build_rom.build_superseded_image(
                bytes(half_corrupt),
                source_name="jk00c-halfcorrupt.bin",
                discard_source_calibrations=True,
                supersessions=registry,
            )

        # Wrong key32@0x5FE0 is rejected even with --discard-source-calibrations.
        bad_key = bytearray(self.jk00c)
        bad_key[0x5FE0] ^= 0x01
        with self.assertRaisesRegex(build_rom.BuildError, "key32@0x5FE0"):
            build_rom.build_superseded_image(
                bytes(bad_key),
                source_name="jk00c-badkey.bin",
                discard_source_calibrations=True,
                supersessions=registry,
            )

        # Same key32 but altered bootloader byte inside [0x0000..0x6EFE) is rejected.
        bad_bl = bytearray(self.jk00c)
        bad_bl[0x1000] ^= 0x01
        with self.assertRaisesRegex(build_rom.BuildError, "bootloader"):
            build_rom.build_superseded_image(
                bytes(bad_bl),
                source_name="jk00c-badbl.bin",
                discard_source_calibrations=True,
                supersessions=registry,
            )

        # Corrupt boot_sum16 (at 0x5FFE, which lies inside [0x0000..0x6EFE), so allow its bl_sha explicitly).
        bad_boot = bytearray(self.jk00c)
        bad_boot[0x5FFE] ^= 0x01
        bad_boot_reg = {
            "JK00C": replace(
                registry["JK00C"],
                allowed_bootloader_sha256=(rom_supersessions.bootloader_sha256(bytes(bad_boot)),),
            )
        }
        with self.assertRaisesRegex(build_rom.BuildError, "boot_sum16"):
            build_rom.build_superseded_image(
                bytes(bad_boot),
                source_name="jk00c-badboot.bin",
                discard_source_calibrations=True,
                supersessions=bad_boot_reg,
            )

        # Corrupted boot header flags at 0x8000/0x8080 fail closed.
        bad_flags = bytearray(self.jk00c)
        bad_flags[0x8000] = 0x00
        bad_flags[0x8080] = 0x00
        with self.assertRaisesRegex(build_rom.BuildError, "boot header flags invalid"):
            build_rom.build_superseded_image(
                bytes(bad_flags),
                source_name="jk00c-badflags.bin",
                discard_source_calibrations=True,
                supersessions=registry,
            )

        # Corrupted retained vector_sum16 at 0x6EFE on 1EK7A (2FZ35YN21) fails closed.
        ek_v2 = bytearray(self._synthetic_unregistered_v2(self.ek7a, "1EK9A", stamp_xor=0xA5))
        ek_v2[0x6EFE] ^= 0xFF
        ek_reg = {
            "1EK9A": rom_supersessions.Supersession(
                source="1EK9A",
                target="1EK7A",
                mcu="SH7059",
                flash_size=0x180000,
                required_key32=(rom_supersessions.key32_5fe0(self.ek7a),),
                allowed_bootloader_sha256=(rom_supersessions.bootloader_sha256(self.ek7a),),
                trim_scope="Z34 13MY 6MT test trim",
                evidence="Corrupted 0x6EFE test",
            )
        }
        with self.assertRaisesRegex(build_rom.BuildError, "retained vector_sum16"):
            build_rom.build_superseded_image(
                bytes(ek_v2),
                rom="1EK7A",
                source_name="1ek9a-bad6efe.bin",
                discard_source_calibrations=True,
                supersessions=ek_reg,
            )

        # Unvalidated/incompatible local registry entry targeting 1EK7A with 1WW3A key/bl fails closed.
        ww3a = self.images["1WW3A"].data
        incompat_reg = {
            "1WW3A": rom_supersessions.Supersession(
                source="1WW3A",
                target="1EK7A",
                mcu="SH7059",
                flash_size=0x180000,
                required_key32=(rom_supersessions.key32_5fe0(ww3a),),
                allowed_bootloader_sha256=(rom_supersessions.bootloader_sha256(ww3a),),
                trim_scope="Incompatible bootloader test",
                evidence="Adversarial fixture",
            )
        }
        with self.assertRaisesRegex(build_rom.BuildError, "1EK7A stock target.*key32@0x5FE0"):
            build_rom.build_superseded_image(
                ww3a,
                rom="1EK7A",
                source_name="1ww3a-stock.bin",
                discard_source_calibrations=True,
                supersessions=incompat_reg,
            )

        # Multi-hop registry passed directly to build_superseded_image is rejected fail-closed.
        multihop_reg = {
            "JK00C": registry["JK00C"],
            "JK00D": rom_supersessions.Supersession(
                source="JK00D",
                target="JK08A",
                mcu="SH7058",
                flash_size=0x100000,
                required_key32=(k32,),
                allowed_bootloader_sha256=(bl_sha,),
                trim_scope="Chain test",
                evidence="Chain test",
            ),
        }
        with self.assertRaisesRegex(build_rom.BuildError, "multi-hop or cyclic"):
            build_rom.build_superseded_image(
                self.jk00c,
                source_name="jk00c-stock.bin",
                discard_source_calibrations=True,
                supersessions=multihop_reg,
            )

    def test_cli_supersession_flag_combinations_fail_closed(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as e1:
                build_rom.main([str(STOCK), "--discard-source-calibrations", "--verify-only"])
            self.assertEqual(e1.exception.code, 2)
            with self.assertRaises(SystemExit) as e2:
                build_rom.main([str(STOCK), "--allow-supersession", "--upgrade", "--verify-only"])
            self.assertEqual(e2.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
