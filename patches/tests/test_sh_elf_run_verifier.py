from dataclasses import replace
import importlib.util
import re
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from patches import map_switching_assembly as assembly_model
from patches import map_switching_layout as layout_model
from patches import can_telemetry
from patches import can_telemetry_assembly
from patches import can_telemetry_profile
from patches import can_telemetry_compose
from patches import can_telemetry_layout
from patches import launch_control_assembly
from patches import launch_control_compose
from patches import launch_control_layout
from patches import runtime_targets


ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "tools/sh-elf-run/verify_map_switching.py"
SPEC = importlib.util.spec_from_file_location("verify_map_switching_sh_elf", MODULE_PATH)
VERIFIER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFIER)

LAUNCH_MODULE_PATH = ROOT / "tools/sh-elf-run/verify_launch_control.py"
LAUNCH_SPEC = importlib.util.spec_from_file_location(
    "verify_launch_control_sh_elf", LAUNCH_MODULE_PATH
)
LAUNCH_VERIFIER = importlib.util.module_from_spec(LAUNCH_SPEC)
LAUNCH_SPEC.loader.exec_module(LAUNCH_VERIFIER)

TELEMETRY_MODULE_PATH = ROOT / "tools/sh-elf-run/verify_can_telemetry.py"
TELEMETRY_SPEC = importlib.util.spec_from_file_location(
    "verify_can_telemetry_sh_elf", TELEMETRY_MODULE_PATH
)
TELEMETRY_VERIFIER = importlib.util.module_from_spec(TELEMETRY_SPEC)
TELEMETRY_SPEC.loader.exec_module(TELEMETRY_VERIFIER)

RUNTIME_MODULE_PATH = ROOT / "tools/sh-elf-run/verify_runtime_targets.py"
RUNTIME_SPEC = importlib.util.spec_from_file_location(
    "verify_runtime_targets_sh_elf", RUNTIME_MODULE_PATH
)
RUNTIME_VERIFIER = importlib.util.module_from_spec(RUNTIME_SPEC)
RUNTIME_SPEC.loader.exec_module(RUNTIME_VERIFIER)


class ShElfRunVerifierTest(unittest.TestCase):
    def test_preprocessor_writes_the_symbols_of_the_included_header(self):
        header = "#define ANSWER 0x2A\n#define RECORD { 0x01, 0x02 }\n"
        source = '.include "answer.h"\ncmp/eq ANSWER,r0\nmov #ANSWER,r1\n.word ANSWER\n'
        original = assembly_model.INCLUDE_DIR
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "answer.h").write_text(header, encoding="utf-8")
            assembly_model.INCLUDE_DIR = Path(directory)
            try:
                self.assertEqual(
                    VERIFIER.preprocess_gnu_source(source),
                    "\ncmp/eq #0x2A,r0\nmov #0x2A,r1\n.word 0x2A\n",
                )
                parsed = assembly_model.parse_source_text(source, "answer.s", 0, 0x10)
            finally:
                assembly_model.INCLUDE_DIR = original
        self.assertEqual(
            [(item.line_number, item.text) for item in parsed.statements],
            [(2, "cmp/eq 0x2A,r0"), (3, "mov #0x2A,r1"), (4, "0x2A")],
        )

    def test_preprocessor_translates_only_dialect_differences(self):
        source = """// comment
.align 4
cmp/eq 0x2,r0
add -0x1,r4
or 0xF0,r0
tst 0x80,r0
cmp/hs r1,r0
mov #0x5,r1
"""
        self.assertEqual(
            VERIFIER.preprocess_gnu_source(source),
            "\n.balign 4\ncmp/eq #0x2,r0\nadd #-0x1,r4\n"
            "or #0xF0,r0\ntst #0x80,r0\ncmp/hs r1,r0\n"
            "mov #0x5,r1\n",
        )

    def test_high_ram_alias_preserves_low_sixteen_bits(self):
        self.assertEqual(VERIFIER.alias_high_ram(0xFFFF5D00), 0x01005D00)
        self.assertEqual(VERIFIER.alias_high_ram(0xFFFE8024), 0x01008024)
        self.assertEqual(VERIFIER.alias_high_ram(0xFFFFFFFF), 0x0100FFFF)
        with self.assertRaisesRegex(VERIFIER.VerificationError, "not a high-RAM address"):
            VERIFIER.alias_high_ram(0xFFFE7FFF)

    def _throttle_scalar_fixture(self):
        layout = layout_model.load_layout()
        stock = layout_model.validate_image(layout).data
        composed = bytearray(stock)
        for hook in layout.hooks:
            composed[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
                hook.width, "big"
            )
        reconstructed = bytearray(
            VERIFIER.THROTTLE_SCALAR_POOL + 4 - VERIFIER.THROTTLE_SCALAR_START
        )
        extent = VERIFIER.THROTTLE_SCALAR_END + 4 - VERIFIER.THROTTLE_SCALAR_START
        reconstructed[:extent] = stock[
            VERIFIER.THROTTLE_SCALAR_START : VERIFIER.THROTTLE_SCALAR_START + extent
        ]
        reconstructed[-4:] = stock[
            VERIFIER.THROTTLE_SCALAR_POOL : VERIFIER.THROTTLE_SCALAR_POOL + 4
        ]
        return layout, stock, composed, reconstructed

    def test_throttle_scalar_binds_clamp_and_original_return_boundary(self):
        layout, stock, composed, reconstructed = self._throttle_scalar_fixture()
        VERIFIER.require_throttle_scalar_consumer_bytes(stock, composed, reconstructed, layout)
        for name in ("stock", "composed"):
            for address in range(
                VERIFIER.THROTTLE_SCALAR_START, VERIFIER.THROTTLE_SCALAR_END + 4, 2
            ):
                with self.subTest(image=name, address=hex(address)):
                    changed = bytearray(stock if name == "stock" else composed)
                    changed[address] ^= 1
                    with self.assertRaisesRegex(
                        VERIFIER.VerificationError, name + " instructions differ"
                    ):
                        VERIFIER.require_throttle_scalar_consumer_bytes(
                            changed if name == "stock" else stock,
                            changed if name == "composed" else composed,
                            reconstructed,
                            layout,
                        )

    def test_throttle_scalar_rejects_changed_pointer_and_incomplete_reconstruction(self):
        layout, stock, composed, reconstructed = self._throttle_scalar_fixture()
        for name in ("stock", "composed"):
            changed = bytearray(stock if name == "stock" else composed)
            changed[VERIFIER.THROTTLE_SCALAR_POOL + 3] ^= 1
            with self.assertRaisesRegex(VERIFIER.VerificationError, name + " pool differs"):
                VERIFIER.require_throttle_scalar_consumer_bytes(
                    changed if name == "stock" else stock,
                    changed if name == "composed" else composed,
                    reconstructed,
                    layout,
                )
        for changed in (reconstructed[:-1], reconstructed + b"\0"):
            with self.assertRaisesRegex(VERIFIER.VerificationError, "extent differs"):
                VERIFIER.require_throttle_scalar_consumer_bytes(stock, composed, changed, layout)

    def test_throttle_scalar_fixture_only_translates_pool_and_outside_return_boundary(self):
        layout, stock, composed, reconstructed = self._throttle_scalar_fixture()
        VERIFIER.require_throttle_scalar_consumer_bytes(stock, composed, reconstructed, layout)
        before = bytes(composed)
        VERIFIER.prepare_throttle_scalar_fixture(composed)
        allowed = {
            address + offset
            for address in (VERIFIER.THROTTLE_SCALAR_POOL, VERIFIER.THROTTLE_SCALAR_END)
            for offset in range(4)
        }
        self.assertLessEqual(
            {i for i, (a, b) in enumerate(zip(before, composed)) if a != b}, allowed
        )
        self.assertEqual(
            composed[VERIFIER.THROTTLE_SCALAR_START : VERIFIER.THROTTLE_SCALAR_END],
            stock[VERIFIER.THROTTLE_SCALAR_START : VERIFIER.THROTTLE_SCALAR_END],
        )
        self.assertEqual(
            composed[VERIFIER.THROTTLE_SCALAR_END : VERIFIER.THROTTLE_SCALAR_END + 4],
            VERIFIER.RETURN_STUB,
        )
        expected = VERIFIER.alias_high_ram(
            int.from_bytes(
                before[VERIFIER.THROTTLE_SCALAR_POOL : VERIFIER.THROTTLE_SCALAR_POOL + 4], "big"
            )
        )
        self.assertEqual(
            int.from_bytes(
                composed[VERIFIER.THROTTLE_SCALAR_POOL : VERIFIER.THROTTLE_SCALAR_POOL + 4], "big"
            ),
            expected,
        )

    def test_throttle_scalar_rejects_a_simulator_stub_overlapping_the_clamp(self):
        layout, _, composed, _ = self._throttle_scalar_fixture()

        def overlapping_stub(fixture, layout):
            fixture[VERIFIER.THROTTLE_SCALAR_START : VERIFIER.THROTTLE_SCALAR_START + 4] = (
                VERIFIER.RETURN_STUB
            )
            return 1

        with patch.object(VERIFIER, "install_stock_return_stubs", overlapping_stub):
            with self.assertRaisesRegex(
                VERIFIER.VerificationError, "simulator fixture changes instructions"
            ):
                VERIFIER.build_dynamic_fixture(SimpleNamespace(data=bytes(composed)), layout, {})

    def test_throttle_scalar_invoke_binding_rejects_changed_or_missing_helper(self):
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory)
            elf, invoke = build / "harness.elf", build / "invoke.o"
            image = b"fixture"
            original = bytes.fromhex("000b0009000b0009000b0009000b0009000b0009000b0009")
            linked = bytearray(original)
            missing = False

            def command(arguments, **kwargs):
                if arguments[0] == VERIFIER.OBJCOPY:
                    section = arguments[4]
                    content = (
                        image
                        if section == ".rom"
                        else (bytes(linked) if arguments[-2] == elf else original)
                    )
                    Path(arguments[-1]).write_bytes(content)
                    return SimpleNamespace(stdout="")
                if arguments[0] == VERIFIER.NM:
                    base = 0x110000 if arguments[-1] == elf else 0
                    names = (
                        "_invoke_r4",
                        "_invoke_r0",
                        "_invoke_r4_r0",
                        "_invoke_throttle_scalar",
                        "_invoke_with_saved_pr",
                        "_invoke_r4_r5",
                    )
                    return SimpleNamespace(
                        stdout="\n".join(
                            f"{base + index * 4:08x} 00000004 T {name}"
                            for index, name in enumerate(names)
                            if not (missing and name == "_invoke_throttle_scalar")
                        )
                    )
                if arguments[0] == VERIFIER.OBJDUMP:
                    return SimpleNamespace(
                        stdout="0 .text 00000018 00110000 00110000 00000000 2**1"
                    )
                raise AssertionError(arguments)

            with patch.object(VERIFIER, "run_command", command):
                ranges, words = VERIFIER._invoke_trace_bindings(elf, invoke, image, build)
                self.assertIn((0x11000C, 0x110010), ranges)
                self.assertIn((0x110010, 0x110014), ranges)
                self.assertIn(0x11000E, words)
                linked[14] ^= 1
                with self.assertRaisesRegex(
                    VERIFIER.VerificationError,
                    "linked invoke instructions differ: _invoke_throttle_scalar",
                ):
                    VERIFIER._invoke_trace_bindings(elf, invoke, image, build)
                linked[:] = original
                missing = True
                with self.assertRaisesRegex(
                    VERIFIER.VerificationError, "exact invoke function extents"
                ):
                    VERIFIER._invoke_trace_bindings(elf, invoke, image, build)

    def _fuel_cut_fixture(self):
        layout = layout_model.load_layout()
        stock = layout_model.validate_image(layout).data
        composed = bytearray(stock)
        for hook in layout.hooks:
            composed[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
                hook.width, "big"
            )
        reconstructed = bytearray(VERIFIER.FUEL_CUT_POOLS[-1] + 4 - VERIFIER.FUEL_CUT_ORIGIN)
        for start, end in (
            (VERIFIER.FUEL_CUT_START, VERIFIER.FUEL_CUT_END),
            (VERIFIER.FUEL_CUT_POOLS[0], VERIFIER.FUEL_CUT_POOLS[-1] + 4),
        ):
            reconstructed[start - VERIFIER.FUEL_CUT_ORIGIN : end - VERIFIER.FUEL_CUT_ORIGIN] = (
                stock[start:end]
            )
        return layout, stock, composed, reconstructed

    def test_fuel_cut_consumer_binds_every_instruction_in_both_images(self):
        layout, stock, composed, reconstructed = self._fuel_cut_fixture()
        VERIFIER.require_fuel_cut_consumer_bytes(stock, composed, reconstructed, layout)
        for name in ("stock", "composed"):
            for address in range(VERIFIER.FUEL_CUT_START, VERIFIER.FUEL_CUT_END, 2):
                with self.subTest(image=name, address=hex(address)):
                    changed = bytearray(stock if name == "stock" else composed)
                    changed[address] ^= 1
                    with self.assertRaisesRegex(
                        VERIFIER.VerificationError, name + " instructions differ"
                    ):
                        VERIFIER.require_fuel_cut_consumer_bytes(
                            changed if name == "stock" else stock,
                            changed if name == "composed" else composed,
                            reconstructed,
                            layout,
                        )

    def test_fuel_cut_consumer_rejects_changed_pools_and_fixture_extent(self):
        layout, stock, composed, reconstructed = self._fuel_cut_fixture()
        for name in ("stock", "composed"):
            for address in VERIFIER.FUEL_CUT_POOLS:
                with self.subTest(image=name, address=hex(address)):
                    changed = bytearray(stock if name == "stock" else composed)
                    changed[address + 3] ^= 1
                    with self.assertRaisesRegex(VERIFIER.VerificationError, name + " pool differs"):
                        VERIFIER.require_fuel_cut_consumer_bytes(
                            changed if name == "stock" else stock,
                            changed if name == "composed" else composed,
                            reconstructed,
                            layout,
                        )
        for changed in (reconstructed[:-1], reconstructed + b"\0"):
            with self.assertRaisesRegex(VERIFIER.VerificationError, "extent differs"):
                VERIFIER.require_fuel_cut_consumer_bytes(stock, composed, changed, layout)

    def test_fuel_cut_translation_only_changes_the_three_bound_ram_words(self):
        layout, stock, composed, reconstructed = self._fuel_cut_fixture()
        VERIFIER.require_fuel_cut_consumer_bytes(stock, composed, reconstructed, layout)
        before = bytes(composed)
        self.assertEqual(VERIFIER.relocate_fuel_cut_consumer_literals(composed), 3)
        allowed = {
            address + offset for address in (0x4F460, 0x4F468, 0x4F46C) for offset in range(4)
        }
        self.assertLessEqual(
            {i for i, (a, b) in enumerate(zip(before, composed)) if a != b}, allowed
        )
        self.assertEqual(
            composed[VERIFIER.FUEL_CUT_START : VERIFIER.FUEL_CUT_END],
            stock[VERIFIER.FUEL_CUT_START : VERIFIER.FUEL_CUT_END],
        )
        for address in (0x4F460, 0x4F468, 0x4F46C):
            original = int.from_bytes(before[address : address + 4], "big")
            self.assertEqual(
                int.from_bytes(composed[address : address + 4], "big"),
                VERIFIER.alias_high_ram(original),
            )

    def test_fuel_cut_rejects_a_simulator_stub_overlapping_tested_instructions(self):
        layout, _, composed, _ = self._fuel_cut_fixture()

        def overlapping_stub(fixture, layout):
            fixture[VERIFIER.FUEL_CUT_START : VERIFIER.FUEL_CUT_START + 4] = VERIFIER.RETURN_STUB
            return 1

        with patch.object(VERIFIER, "install_stock_return_stubs", overlapping_stub):
            with self.assertRaisesRegex(
                VERIFIER.VerificationError, "simulator fixture changes instructions"
            ):
                VERIFIER.build_dynamic_fixture(SimpleNamespace(data=bytes(composed)), layout, {})

    def test_ram_relocation_changes_only_declared_long_data(self):
        fixture = bytearray(32)
        fixture[4:8] = (0xFFFF5D00).to_bytes(4, "big")
        fixture[8:12] = (0x00026388).to_bytes(4, "big")
        fixture[12:14] = bytes.fromhex("d304")
        parsed = assembly_model.ParsedSource(
            Path("fixture.s"),
            {},
            (
                assembly_model.SourceStatement(1, 4, "long", "0xFFFF5D00", 4),
                assembly_model.SourceStatement(2, 8, "long", "0x00026388", 4),
                assembly_model.SourceStatement(3, 12, "instruction", "mov.l @(x,pc),r3", 2),
            ),
        )

        count = VERIFIER.relocate_assembly_ram_literals(fixture, {"fixture": parsed})

        self.assertEqual(count, 1)
        self.assertEqual(fixture[4:8], (0x01005D00).to_bytes(4, "big"))
        self.assertEqual(fixture[8:12], (0x00026388).to_bytes(4, "big"))
        self.assertEqual(fixture[12:14], bytes.fromhex("d304"))

    def test_serializer_stub_aligns_pc_relative_literal(self):
        status_alias = 0x0100B0F2

        aligned = RUNTIME_VERIFIER._feedback_serializer_stub(0x00116E4C, status_alias)
        halfword_aligned = RUNTIME_VERIFIER._feedback_serializer_stub(0x000CCB32, status_alias)

        self.assertEqual(aligned[16:20], status_alias.to_bytes(4, "big"))
        self.assertEqual(halfword_aligned[14:18], status_alias.to_bytes(4, "big"))

    def test_dynamic_map_values_differ_without_touching_canonical_data(self):
        fixture = bytearray(range(64))
        original = bytes(fixture)
        family = SimpleNamespace(
            canonical_address=4,
            copies=(16, 24),
            byte_length=4,
        )
        layout = SimpleNamespace(families=(family,))

        changed = VERIFIER.differentiate_map_copies(fixture, layout)

        self.assertEqual(changed, 8)
        self.assertEqual(fixture[4:8], original[4:8])
        self.assertNotEqual(fixture[16:20], original[16:20])
        self.assertNotEqual(fixture[24:28], original[24:28])

    def test_stock_stub_set_is_derived_from_authoritative_hooks(self):
        layout = layout_model.load_layout()
        fixture = bytearray(VERIFIER.ROM_SIZE)

        count = VERIFIER.install_stock_return_stubs(fixture, layout)

        self.assertEqual(count, 14)
        targets = {
            hook.stock
            for hook in layout.hooks
            if hook.key
            in {
                "selector_host_call",
                "startup_initializer",
                "overrun_cut_lookup",
                "overrun_restore_lookup",
                "ignition_lookup_493e8",
                "ignition_lookup_4e1c0_a",
                "ignition_lookup_4e1c0_b",
                "fuel_compensation_lookup_2c648",
                "fuel_compensation_lookup_3be3c",
                "exhaust_cvtc_target_lookup",
                "idle_ignition_lookup",
                "cruise_feedback_serializer",
                "stationary_rx_dispatch",
                "tach_180_serializer",
                "tach_1f9_serializer",
                "eeprom_periodic_task",
            }
        } | {
            layout.eeprom_persistence.stock_sci2_acquire,
            layout.eeprom_persistence.stock_sci2_release,
        }
        for target in targets:
            with self.subTest(target=target):
                self.assertEqual(fixture[target : target + 4], VERIFIER.RETURN_STUB)

    def test_incident_fixture_keeps_exact_failed_words(self):
        source = (ROOT / "tools/sh-elf-run/delay_slot_probe.s").read_text()
        self.assertIn(".word 0xafac", source)
        self.assertIn(".word SLOT_WORD", source)
        self.assertEqual(VERIFIER.INCIDENT_ADDRESS, 0xD2314)
        self.assertEqual(VERIFIER.INCIDENT_UNSAFE_SLOT_WORD, 0xD304)
        self.assertEqual(VERIFIER.INCIDENT_SAFE_SLOT_WORD, 0x0009)

    def test_verifier_uses_only_the_current_composer(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("build_map_switching_", source)
        self.assertIn("map_switching_compose as composer", source)
        self.assertIn("require_composition(layout, blobs)", source)

    def test_runner_pins_default_without_changing_user_context(self):
        main_source = (ROOT / "tools/sh-elf-run/run.sh").read_text(encoding="utf-8")
        external_source = (ROOT / "tools/sh-elf-run/run-npkern.sh").read_text(encoding="utf-8")
        for source, entry in (
            (main_source, 'python3 "$tool_dir/docker_lifecycle.py"'),
            (external_source, "docker build"),
        ):
            with self.subTest(source=source.splitlines()[0]):
                context = source.index("DOCKER_CONTEXT=default")
                export = source.index("export DOCKER_CONTEXT")
                unset = source.index("unset DOCKER_HOST")
                first_docker = source.index(entry)
                self.assertLess(context, export)
                self.assertLess(export, unset)
                self.assertLess(unset, first_docker)
                self.assertNotIn("docker context use", source)

    def test_npkern_is_an_explicit_revision_locked_external_gate(self):
        main_source = (ROOT / "tools/sh-elf-run/run.sh").read_text(encoding="utf-8")
        external_source = (ROOT / "tools/sh-elf-run/run-npkern.sh").read_text(encoding="utf-8")
        self.assertIn("--with-npkern", main_source)
        self.assertIn("status=SKIP reason=not_requested", main_source)
        self.assertIn(
            "d364011963c1da59a907ca291e1c0602977e9fd0",
            external_source,
        )
        self.assertIn("revision_mismatch", external_source)
        self.assertIn("source_dirty", external_source)
        self.assertIn("status=SKIP reason=source_missing", external_source)

    def test_launch_control_composition_lock_matches_manifest(self):
        layout = launch_control_layout.load_layout()
        blobs = launch_control_assembly.load_payloads(layout)

        result = launch_control_compose.compose(layout=layout, blobs=blobs)

        self.assertEqual(result.sha256, layout.expected_composition_sha256)
        self.assertEqual(result.instruction_count, layout.assembled_instruction_count)
        self.assertEqual(result.diagnostic_count, 12)

    def test_launch_control_stock_stubs_come_from_both_manifests(self):
        base_layout = layout_model.load_layout()
        launch_layout = launch_control_layout.load_layout()
        fixture = bytearray(VERIFIER.ROM_SIZE)

        count = LAUNCH_VERIFIER.install_stock_return_stubs(fixture, base_layout, launch_layout)

        self.assertGreaterEqual(count, 6)
        for address in (0xD09D8, 0x2C648, 0xA9554, 0x2A892, 0x670C2, 0x6714C):
            with self.subTest(address=address):
                self.assertEqual(
                    fixture[address : address + 4],
                    LAUNCH_VERIFIER.RETURN_STUB,
                )
        self.assertEqual(
            fixture[0xC5372 : 0xC5372 + len(LAUNCH_VERIFIER.FEEDBACK_SERIALIZER_STUB)],
            LAUNCH_VERIFIER.FEEDBACK_SERIALIZER_STUB,
        )

    def test_top_level_gate_registers_launch_control(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        harness = (ROOT / "tools/sh-elf-run/launch_control_harness.c").read_text(encoding="utf-8")

        self.assertIn("verify_launch_control.verify", source)
        self.assertIn("VQ_SH_ELF_LAUNCH_CONTROL status=PASS", harness)

    def test_can_telemetry_composition_lock_matches_verifier(self):
        layout = can_telemetry_layout.load_layout()
        blobs = can_telemetry_assembly.load_payloads(layout)

        result = TELEMETRY_VERIFIER.require_composition(layout, blobs)

        self.assertEqual(result.sha256, layout.expected_composition_sha256)
        self.assertEqual(result.instruction_count, layout.assembled_instruction_count)
        self.assertEqual(result.code_entry_count, len(layout.code_regions))

    def test_can_telemetry_verifier_refuses_an_unlocked_composition(self):
        layout = can_telemetry_layout.load_layout()
        blobs = can_telemetry_assembly.load_payloads(layout)
        unlocked = replace(layout, expected_composition_sha256="0" * 64)

        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "does not lock its composition"
        ):
            TELEMETRY_VERIFIER.require_composition(unlocked, blobs)

    def test_can_telemetry_harness_rejects_invalid_v3_config_fields(self):
        harness = (ROOT / "tools/sh-elf-run/can_telemetry_harness.c").read_text(encoding="utf-8")

        for case in (
            "CONFIG_MAGIC",
            "CONFIG_VERSION",
            "CONFIG_ENABLED_HIGH",
            "CONFIG_RESERVED4",
            "CONFIG_RESERVED5",
            "CONFIG_DIVISOR_ZERO",
            "CONFIG_RESERVED7",
            "CONFIG_CAN_ID_ZERO",
            "CONFIG_CAN_ID_HIGH",
            "CONFIG_SCHEMA_CRC",
            "CONFIG_INTEGRITY",
        ):
            with self.subTest(case=case):
                self.assertIn(f"case {case}:", harness)

    def test_can_telemetry_harness_covers_all_core_table_bytes_and_wire_frames(self):
        manifest = can_telemetry_profile.load_manifest()
        harness = (ROOT / "tools/sh-elf-run/can_telemetry_harness.c").read_text(encoding="utf-8")

        self.assertEqual(len(manifest.frames), 9)
        self.assertEqual(len(manifest.fields), 51)
        self.assertIn(f"index < {len(manifest.frames) * 8}U", harness)
        self.assertIn("WIRE_FRAME id=0x%03x", harness)
        self.assertIn("test_eight_phase_schedule_and_watch_roundtrip", harness)
        self.assertIn("test_watch_fail_closed_corruption", harness)
        for rom in runtime_targets.RELOCATED_ROMS:
            with self.subTest(rom=rom):
                self.assertIsNone(runtime_targets.load_runtime_target(rom).telemetry_layout)

    def test_can_telemetry_relocator_supports_generated_pointer_rows(self):
        fixture = bytearray(32)
        fixture[4:16] = bytes.fromhex("ffff5e00000d4e00ffff1234")
        parsed = assembly_model.ParsedSource(
            Path("tables.s"),
            {},
            (
                assembly_model.SourceStatement(
                    1,
                    4,
                    "long",
                    "0xFFFF5E00, 0x000D4E00, 0xFFFF1234",
                    12,
                ),
            ),
        )

        count = TELEMETRY_VERIFIER.relocate_telemetry_ram_literals(fixture, {"tables": parsed})

        self.assertEqual(count, 2)
        self.assertEqual(fixture[4:8], bytes.fromhex("01005e00"))
        self.assertEqual(fixture[8:12], bytes.fromhex("000d4e00"))
        self.assertEqual(fixture[12:16], bytes.fromhex("01001234"))

    def test_can_telemetry_dynamic_transform_preserves_instructions(self):
        base_layout = layout_model.load_layout()
        launch_layout = launch_control_layout.load_layout()
        telemetry_layout = can_telemetry_layout.load_layout()
        parsed = can_telemetry_assembly.validate_assembly_sources(telemetry_layout)
        composition = can_telemetry_compose.compose(layout=telemetry_layout)

        fixture, base_count, launch_count, telemetry_count, _, stubs = (
            TELEMETRY_VERIFIER.build_dynamic_fixture(
                composition,
                base_layout,
                launch_layout,
                telemetry_layout,
                parsed,
            )
        )

        self.assertGreater(base_count, 0)
        self.assertGreater(launch_count, 0)
        self.assertGreater(telemetry_count, 0)
        self.assertEqual(stubs, 12)
        self.assertEqual(
            fixture[
                TELEMETRY_VERIFIER.TRAPA_VECTOR_ADDRESS : TELEMETRY_VERIFIER.TRAPA_VECTOR_ADDRESS
                + 4
            ],
            (0xD4800).to_bytes(4, "big"),
        )
        for unit in telemetry_layout.assembly_units:
            for statement in parsed[unit.key].statements:
                if statement.kind != "instruction":
                    continue
                self.assertEqual(
                    fixture[statement.address : statement.address + 2],
                    composition.data[statement.address : statement.address + 2],
                )

    def test_top_level_gate_registers_can_telemetry(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        verifier = TELEMETRY_MODULE_PATH.read_text(encoding="utf-8")
        harness = (ROOT / "tools/sh-elf-run/can_telemetry_harness.c").read_text(encoding="utf-8")
        exception = (ROOT / "tools/sh-elf-run/invoke_exception.s").read_text(encoding="utf-8")

        self.assertIn("verify_can_telemetry.verify", source)
        self.assertIn("can_telemetry_cases", source)
        self.assertIn("can_telemetry_harness.c", verifier)
        layout = can_telemetry_layout.load_layout()
        manifest = can_telemetry_profile.load_manifest()
        pattern = TELEMETRY_VERIFIER.dynamic_marker_pattern(layout, manifest)
        printed = re.search(
            r'"(VQ_SH_ELF_CAN_TELEMETRY status=PASS [^"]*)"\s*"([^"]*)\\n"',
            harness,
        )
        self.assertIsNotNone(printed)
        marker = (
            (printed.group(1) + printed.group(2))
            .replace("cases=%lu", "cases=37")
            .replace("frames=%u", f"frames={len(manifest.frames)}")
        )
        self.assertIsNotNone(re.fullmatch(pattern, marker))
        self.assertIsNone(re.fullmatch(pattern, marker.replace("cases=37", "cases=0")))
        fewer = replace(layout, code_regions=layout.code_regions[1:])
        self.assertIsNone(
            re.fullmatch(TELEMETRY_VERIFIER.dynamic_marker_pattern(fewer, manifest), marker)
        )
        self.assertIn("trapa #0x40", exception)

    def test_top_level_gate_registers_relocated_runtime_targets(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        verifier = (ROOT / "tools/sh-elf-run/verify_runtime_targets.py").read_text(encoding="utf-8")
        map_harness = (ROOT / "tools/sh-elf-run/map_switching_harness.c").read_text(
            encoding="utf-8"
        )
        telemetry_harness = (ROOT / "tools/sh-elf-run/can_telemetry_harness.c").read_text(
            encoding="utf-8"
        )

        self.assertIn("verify_runtime_targets.verify", source)
        self.assertIn("runtime_target_cases", source)
        self.assertIn("runtime_targets.RELOCATED_ROMS", verifier)
        self.assertIn("TARGET_DUAL_CVTC", map_harness)
        self.assertIn("TARGET_VQ37", map_harness)
        self.assertIn("NATIVE_FUEL_CUT", map_harness)
        self.assertIn("native_fuel=20", map_harness)
        self.assertIn("vq37_native_fuel_cut", verifier)
        self.assertIn("TELEMETRY_TAIL_CHAIN", verifier)
        self.assertIn("RTE_STUB", verifier)

    def test_harness_configuration_fixture_is_the_generated_record(self):
        manifest = can_telemetry_profile.load_manifest()
        expected = can_telemetry.Configuration(
            enabled=True,
            can_id=manifest.candidate_can_id,
            tick_divisor=manifest.candidate_tick_divisor,
        ).to_bytes(manifest)
        header = can_telemetry_profile.DEFAULT_IDENTITY.read_text(encoding="utf-8")
        record = re.search(
            r"^#define TELEMETRY_CONFIGURATION \{ (?P<bytes>[^}]*) \}$",
            header,
            re.MULTILINE,
        )

        self.assertIsNotNone(record)
        self.assertEqual(
            bytes(int(item, 16) for item in record["bytes"].split(", ")),
            expected,
        )
        self.assertIsNone(TELEMETRY_VERIFIER.require_harness_configuration())

    def test_harness_with_its_own_configuration_fails_the_gate(self):
        source = TELEMETRY_VERIFIER.HARNESS_SOURCE.read_text(encoding="utf-8")
        include, fixture = TELEMETRY_VERIFIER.HARNESS_CONFIGURATION
        spelled = (
            "static const uint8_t configuration[16] = { 0x43, 0x54, 0x02, "
            "0x01, 0x07, 0x0B, 0x01, 0x00, 0x06, 0xF0, 0x64, 0x74, 0x54, "
            "0x45, 0x4C, 0x32 };"
        )
        drifts = (
            ("configuration", fixture, spelled),
            ("include", include, ""),
        )
        original = TELEMETRY_VERIFIER.HARNESS_SOURCE
        with tempfile.TemporaryDirectory() as directory:
            drifted = Path(directory) / "can_telemetry_harness.c"
            for name, carried, replacement in drifts:
                with self.subTest(drift=name):
                    self.assertEqual(source.count(carried), 1)
                    drifted.write_text(
                        source.replace(carried, replacement),
                        encoding="utf-8",
                    )
                    TELEMETRY_VERIFIER.HARNESS_SOURCE = drifted
                    try:
                        with self.assertRaises(TELEMETRY_VERIFIER.VerificationError):
                            TELEMETRY_VERIFIER.require_harness_configuration()
                    finally:
                        TELEMETRY_VERIFIER.HARNESS_SOURCE = original

    def test_case_parser_requires_one_numeric_marker(self):
        self.assertEqual(TELEMETRY_VERIFIER.marker_cases("controlled cases=37"), 37)
        for output in ("no counter here", "cases=1 and cases=2"):
            with self.subTest(output=output):
                with self.assertRaises(TELEMETRY_VERIFIER.VerificationError):
                    TELEMETRY_VERIFIER.marker_cases(output)


if __name__ == "__main__":
    unittest.main()
