import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from patches import map_switching_assembly as assembly_model
from patches import map_switching_layout as layout_model
from patches import runtime_targets


ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "tools/sh-elf-run/verify_map_switching.py"
SPEC = importlib.util.spec_from_file_location("verify_map_switching_sh_elf", MODULE_PATH)
VERIFIER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFIER)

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


class ShElfRunCoverageTest(unittest.TestCase):
    @staticmethod
    def can_wrapper_pc_fixture():
        image = bytearray(0x400)
        rows = (
            (0x100, 9, "nop"),
            (0x102, 0xD004, "mov.l @(main_callee,pc),r0"),
            (0x104, 0x400B, "jsr @r0"),
            (0x106, 9, "nop"),
            (0x108, 11, "rts"),
            (0x10A, 9, "nop"),
            (0x180, 0xD003, "mov.l @(knock_callee,pc),r0"),
            (0x182, 0x400B, "jsr @r0"),
            (0x184, 9, "nop"),
            (0x186, 11, "rts"),
            (0x188, 9, "nop"),
            (0x200, 0x8BFE, "bf repeat"),
            (0x202, 0xD004, "mov.l @(startup_callee,pc),r0"),
            (0x204, 0x400B, "jsr @r0"),
            (0x206, 9, "nop"),
            (0x208, 11, "rts"),
            (0x20A, 9, "nop"),
        )
        statements = []
        for index, (pc, word, text) in enumerate(rows):
            image[pc : pc + 2] = word.to_bytes(2, "big")
            statements.append(assembly_model.SourceStatement(index, pc, "instruction", text, 2))
        labels = {
            "main_callee": 0x114,
            "knock_callee": 0x190,
            "startup_callee": 0x214,
            "repeat": 0x200,
        }
        for pc, target in ((0x114, 0x300), (0x190, 0x304), (0x214, 0x308)):
            image[pc : pc + 4] = target.to_bytes(4, "big")
            image[target : target + 4] = TELEMETRY_VERIFIER.RETURN_STUB
            statements.append(assembly_model.SourceStatement(30, pc, "long", hex(target), 4))
        labels["ram_operand"] = 0x230
        image[0x230:0x234] = (0xFFFF5E00).to_bytes(4, "big")
        statements.append(assembly_model.SourceStatement(31, 0x230, "long", "0xffff5e00", 4))
        parsed = {
            "wrappers": assembly_model.ParsedSource(
                Path("CAN-wrappers.s"), labels, tuple(statements)
            )
        }
        names = dict(main_wrapper=0x100, knock_wrapper=0x180, startup_wrapper=0x200)
        layout = SimpleNamespace(
            assembly_unit_by_key={"wrappers": SimpleNamespace(code_regions=tuple(names))},
            code_region_by_key={name: SimpleNamespace(entry=pc) for name, pc in names.items()},
        )
        invokes = {0x4000: 0x400B, 0x4002: 9, 0x4004: 9}

        def events(pcs, delays):
            return [
                (pc, int.from_bytes(image[pc : pc + 2], "big"), int(pc in delays)) for pc in pcs
            ]

        prefix = [(0x4000, 0x400B, 0), (0x4002, 9, 1)]
        suffix = [(0x4004, 9, 0)]
        main = (
            prefix
            + events(
                (0x100, 0x102, 0x104, 0x106, 0x300, 0x302, 0x108, 0x10A), {0x106, 0x302, 0x10A}
            )
            + suffix
        )
        knock = (
            prefix
            + events((0x180, 0x182, 0x184, 0x304, 0x306, 0x186, 0x188), {0x184, 0x306, 0x188})
            + suffix
        )
        startup = (
            prefix
            + events(
                (0x200, 0x200, 0x202, 0x204, 0x206, 0x308, 0x30A, 0x208, 0x20A),
                {0x206, 0x30A, 0x20A},
            )
            + suffix
        )
        control_rows = (
            (0x240, 0xB0AA, "bsr telemetry_config_valid"),
            (0x242, 9, "nop"),
            (0x244, 11, "rts"),
            (0x246, 9, "nop"),
            (0x260, 0xB09A, "bsr telemetry_config_valid"),
            (0x262, 9, "nop"),
            (0x264, 11, "rts"),
            (0x266, 9, "nop"),
        )
        for pc, word, text in control_rows:
            image[pc : pc + 2] = word.to_bytes(2, "big")
        parsed["control"] = assembly_model.ParsedSource(
            Path("CAN-control.s"),
            {"telemetry_config_valid": 0x398},
            tuple(
                assembly_model.SourceStatement(index, pc, "instruction", text, 2)
                for index, (pc, word, text) in enumerate(control_rows)
            ),
        )
        layout.assembly_unit_by_key["control"] = SimpleNamespace(
            code_regions=("hcan1_init_wrapper", "control_poll")
        )
        layout.code_region_by_key.update(
            hcan1_init_wrapper=SimpleNamespace(entry=0x240),
            control_poll=SimpleNamespace(entry=0x260),
        )
        controls = {}
        margin_rows = (
            (0x2B0, 0xD005, "mov.l @(margin_callee,pc),r0"),
            (0x2B2, 0x400B, "jsr @r0"),
            (0x2B4, 9, "nop"),
            (0x2B6, 0x8901, "bt margin_done"),
            (0x2B8, 0xE001, "mov #1,r0"),
            (0x2BA, 9, "nop"),
            (0x2BC, 11, "rts"),
            (0x2BE, 9, "nop"),
            (0x390, 11, "rts"),
            (0x392, 9, "nop"),
            (0x398, 0x8904, "bt telemetry_config_invalid"),
            (0x39A, 0xE001, "mov #1,r0"),
            (0x39C, 0xA000, "bra valid_return"),
            (0x39E, 9, "nop"),
            (0x3A0, 11, "rts"),
            (0x3A2, 9, "nop"),
            (0x3A4, 0xE000, "mov #0,r0"),
            (0x3A6, 11, "rts"),
            (0x3A8, 9, "nop"),
            (0x3AA, 9, "nop"),
        )
        for pc, word, text in margin_rows:
            image[pc : pc + 2] = word.to_bytes(2, "big")
        for entry in (0x240, 0x260):
            for valid in (True, False):
                body = (
                    (0x398, 0x39A, 0x39C, 0x39E, 0x3A0, 0x3A2)
                    if valid
                    else (0x398, 0x3A4, 0x3A6, 0x3A8)
                )
                controls[entry, valid] = (
                    prefix
                    + events((entry, entry + 2), {entry + 2})
                    + events(body, {0x39E, 0x3A2, 0x3A8})
                    + events((entry + 4, entry + 6), {entry + 6})
                    + suffix
                )
        image[0x2C8:0x2CC] = (0x310).to_bytes(4, "big")
        evaluator = TELEMETRY_VERIFIER.knock_evaluator_stub(0x310)
        image[0x310 : 0x310 + len(evaluator)] = evaluator
        layout.hook_by_key = {"knock_margin_latch": SimpleNamespace(stock=0x310)}
        request_rows = (
            (0x3AC, 0xB010, "bsr telemetry_build_bank"),
            (0x3AE, 9, "nop"),
            (0x3B0, 0xB006, "bsr telemetry_request_frame"),
            (0x3B2, 9, "nop"),
            (0x3B4, 9, "nop"),
            (0x3C0, 0x2008, "tst r0,r0"),
            (0x3C2, 0x8901, "bt request_join"),
            (0x3C4, 0xA000, "bra request_join"),
            (0x3C6, 9, "nop"),
            (0x3C8, 0x8BFE, "bf request_loop"),
            (0x3CA, 11, "rts"),
            (0x3CC, 9, "nop"),
            (0x3D0, 0x8B00, "bf build_join"),
            (0x3D2, 9, "nop"),
            (0x3D4, 11, "rts"),
            (0x3D6, 9, "nop"),
            (0x3E0, 11, "rts"),
            (0x3E2, 9, "nop"),
        )
        for pc, word, text in request_rows:
            image[pc : pc + 2] = word.to_bytes(2, "big")
        parsed["capture"] = assembly_model.ParsedSource(
            Path("CAN-capture.s"),
            {
                "margin_callee": 0x2C8,
                "margin_done": 0x2BC,
                "telemetry_config_valid": 0x398,
                "telemetry_config_invalid": 0x3A4,
                "valid_return": 0x3A0,
                "telemetry_request_frame": 0x3C0,
                "request_join": 0x3C8,
                "request_loop": 0x3C8,
                "telemetry_build_bank": 0x3D0,
                "build_join": 0x3D4,
            },
            tuple(
                assembly_model.SourceStatement(index, pc, "instruction", text, 2)
                for index, (pc, word, text) in enumerate(margin_rows + request_rows)
            )
            + (assembly_model.SourceStatement(40, 0x2C8, "long", "0x310", 4),),
        )
        layout.assembly_unit_by_key["capture"] = SimpleNamespace(
            code_regions=(
                "capture",
                "watch_slot",
                "build_bank",
                "knock_margin_wrapper",
                "request_frame",
            )
        )
        layout.code_region_by_key.update(
            knock_margin_wrapper=SimpleNamespace(
                entry=0x2B0, span=SimpleNamespace(start=0x2B0, end=0x2D0)
            ),
            capture=SimpleNamespace(entry=0x390, span=SimpleNamespace(start=0x390, end=0x3AA)),
            build_bank=SimpleNamespace(entry=0x3D0, span=SimpleNamespace(start=0x3D0, end=0x3D8)),
            request_frame=SimpleNamespace(
                entry=0x3C0, span=SimpleNamespace(start=0x3C0, end=0x3CE)
            ),
            watch_slot=SimpleNamespace(entry=0x3E0, span=SimpleNamespace(start=0x3E0, end=0x3E4)),
        )
        for take in (True, False):
            pcs = (0x2B0, 0x2B2, 0x2B4, *range(0x310, 0x328, 2), 0x2B6)
            pcs += (0x2BC, 0x2BE) if take else (0x2B8, 0x2BA, 0x2BC, 0x2BE)
            controls[0x2B0, take] = prefix + events(pcs, {0x2B4, 0x326, 0x2BE}) + suffix
        bank_tail = (0x3C8, 0x3C8, 0x3CA, 0x3CC)
        controls[0x3C0, True] = prefix + events((0x3C0, 0x3C2, *bank_tail), {0x3CC}) + suffix
        controls[0x3C0, False] = (
            prefix + events((0x3C0, 0x3C2, 0x3C4, 0x3C6, *bank_tail), {0x3C6, 0x3CC}) + suffix
        )
        controls[0x3D0, True] = prefix + events((0x3D0, 0x3D4, 0x3D6), {0x3D6}) + suffix
        controls[0x3D0, False] = prefix + events((0x3D0, 0x3D2, 0x3D4, 0x3D6), {0x3D6}) + suffix
        controls[0x390, True] = prefix + events((0x390, 0x392), {0x392}) + suffix
        controls[0x3E0, True] = prefix + events((0x3E0, 0x3E2), {0x3E2}) + suffix
        for pc, word, text in (
            (0x1E0, 0x002B, "rte"),
            (0x1E2, 9, "nop"),
            (0x1E8, 11, "rts"),
            (0x1EA, 9, "nop"),
            (0x1F0, 11, "rts"),
            (0x1F2, 9, "nop"),
            (0x1F8, 11, "rts"),
            (0x1FA, 9, "nop"),
        ):
            image[pc : pc + 2] = word.to_bytes(2, "big")
        parsed["completion"] = assembly_model.ParsedSource(
            Path("CAN-completion.s"),
            {"telemetry_handle_completion": 0x1E8},
            (
                assembly_model.SourceStatement(0, 0x1E0, "instruction", "rte", 2),
                assembly_model.SourceStatement(1, 0x1E2, "instruction", "nop", 2),
                assembly_model.SourceStatement(2, 0x1E8, "instruction", "rts", 2),
                assembly_model.SourceStatement(3, 0x1EA, "instruction", "nop", 2),
                assembly_model.SourceStatement(4, 0x1F0, "instruction", "rts", 2),
                assembly_model.SourceStatement(5, 0x1F2, "instruction", "nop", 2),
            ),
        )
        parsed["ecu_control"] = assembly_model.ParsedSource(
            Path("CAN-ecu-control.s"),
            {"telemetry_ecu_control_dispatch": 0x1F8},
            (
                assembly_model.SourceStatement(0, 0x1F8, "instruction", "rts", 2),
                assembly_model.SourceStatement(1, 0x1FA, "instruction", "nop", 2),
            ),
        )
        layout.assembly_unit_by_key["completion"] = SimpleNamespace(
            code_regions=("sle1_isr", "completion", "control_dispatch")
        )
        layout.assembly_unit_by_key["ecu_control"] = SimpleNamespace(code_regions=("ecu_control",))
        layout.code_region_by_key.update(
            sle1_isr=SimpleNamespace(entry=0x1E0, span=SimpleNamespace(start=0x1E0, end=0x1E4)),
            completion=SimpleNamespace(entry=0x1E8, span=SimpleNamespace(start=0x1E8, end=0x1EC)),
            control_dispatch=SimpleNamespace(
                entry=0x1F0, span=SimpleNamespace(start=0x1F0, end=0x1F4)
            ),
            ecu_control=SimpleNamespace(entry=0x1F8, span=SimpleNamespace(start=0x1F8, end=0x1FC)),
        )
        controls[0x1E0, True] = events((0x1E0, 0x1E2), {0x1E2})
        controls[0x1E8, True] = prefix + events((0x1E8, 0x1EA), {0x1EA}) + suffix
        controls[0x1F0, True] = prefix + events((0x1F0, 0x1F2), {0x1F2}) + suffix
        controls[0x1F8, True] = prefix + events((0x1F8, 0x1FA), {0x1FA}) + suffix
        return image, layout, parsed, invokes, main, knock, startup, controls

    def test_can_wrapper_coverage_requires_entries_instructions_and_loop_outcomes(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        control_records = [row for trace in controls.values() for row in trace]
        require = lambda records: TELEMETRY_VERIFIER.require_wrapper_coverage(
            records + control_records, image, layout, parsed, invokes
        )
        self.assertEqual(
            require(main + knock + startup),
            dict(
                entries=15,
                instructions=65,
                outcomes=12,
                delay_slots=24,
                call_return_paths=19,
                config_return_paths=4,
            ),
        )
        for records, message in (
            (knock + startup, "uncovered CAN wrapper entry 0x00000100"),
            (main + knock + startup[:2] + startup[3:], "uncovered CAN wrapper outcome"),
            (
                [row for row in main if row[0] != 0x102] + knock + startup,
                "uncovered CAN wrapper instruction 0x00000102",
            ),
        ):
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(TELEMETRY_VERIFIER.VerificationError, message),
            ):
                require(records)

    def test_hcan_mailbox_movl_guard_rejects_32bit_mailbox_access(self):
        bad = assembly_model.ParsedSource(
            Path("bad-mb.s"),
            {"mb31": 0x110},
            (
                assembly_model.SourceStatement(0, 0x100, "instruction", "mov.l @(mb31,pc),r4", 2),
                assembly_model.SourceStatement(1, 0x102, "instruction", "mov.l @(0x8,r4),r0", 2),
                assembly_model.SourceStatement(2, 0x110, "long", "0xffffdce0", 4),
            ),
        )
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError,
            "prohibited 32-bit mov.l on 16-bit HCAN-II mailbox register",
        ):
            TELEMETRY_VERIFIER.require_no_hcan_mailbox_movl({"control": bad})

    def test_can_wrapper_coverage_rejects_wrong_opcode_delay_callee_and_return(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        control_records = [row for trace in controls.values() for row in trace]
        errors = (
            TELEMETRY_VERIFIER.VerificationError,
            TELEMETRY_VERIFIER.base_verifier.VerificationError,
        )
        for pc, target, delay, message in (
            (0x102, 0x102, 0, "executed CAN opcode"),
            (0x106, 0x106, 0, "missing executed delay slot"),
            (0x300, 0x304, 0, "executed CAN callee"),
            (0x108, 0x102, 0, "executed CAN return"),
        ):
            changed = list(main)
            index = next(index for index, row in enumerate(changed) if row[0] == pc)
            word = 9 if pc == 0x102 else int.from_bytes(image[target : target + 2], "big")
            changed[index] = (target, word, delay)
            with self.subTest(message=message), self.assertRaisesRegex(errors, message):
                TELEMETRY_VERIFIER.require_wrapper_coverage(
                    changed + knock + startup + control_records, image, layout, parsed, invokes
                )
        with self.assertRaisesRegex(TELEMETRY_VERIFIER.VerificationError, "lacks its invoke frame"):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                main[2:] + knock + startup + control_records, image, layout, parsed, invokes
            )
        changed = bytearray(image)
        changed[0x350:0x356] = bytes.fromhex("400b00090009")
        foreign = [(0x350, 0x400B, 0), (0x352, 9, 1)] + main[2:]
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "origin is outside bound invoke code"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                foreign + knock + startup + control_records, changed, layout, parsed, invokes
            )
        changed = bytearray(image)
        changed[0x114:0x118] = (0x304).to_bytes(4, "big")
        with self.assertRaisesRegex(TELEMETRY_VERIFIER.VerificationError, "executed CAN callee"):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                main + knock + startup + control_records, changed, layout, parsed, invokes
            )

    def test_can_wrappers_reject_post_stub_instruction_changes_and_new_transfer_forms(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        control_records = [row for trace in controls.values() for row in trace]
        TELEMETRY_VERIFIER.require_wrapper_instruction_bytes(image, image, parsed, layout)
        for row in parsed["wrappers"].statements:
            changed = bytearray(image)
            changed[row.address] ^= 1
            with self.subTest(pc=hex(row.address)):
                if row.kind == "instruction":
                    with self.assertRaisesRegex(
                        TELEMETRY_VERIFIER.VerificationError,
                        "simulator changes CAN wrapper instruction",
                    ):
                        TELEMETRY_VERIFIER.require_wrapper_instruction_bytes(
                            changed, image, parsed, layout
                        )
                elif row.address == parsed["wrappers"].labels["ram_operand"]:
                    changed[row.address : row.address + 4] = VERIFIER.alias_high_ram(
                        0xFFFF5E00
                    ).to_bytes(4, "big")
                    TELEMETRY_VERIFIER.require_wrapper_instruction_bytes(
                        changed, image, parsed, layout
                    )
                else:
                    original_target = int.from_bytes(image[row.address : row.address + 4], "big")
                    other_target = 0x304 if original_target != 0x304 else 0x300
                    changed[row.address : row.address + 4] = other_target.to_bytes(4, "big")
                    self.assertTrue(
                        all(
                            changed[item.address : item.address + 2]
                            == image[item.address : item.address + 2]
                            for item in parsed["wrappers"].statements
                            if item.kind == "instruction"
                        )
                    )
                    with (
                        tempfile.TemporaryDirectory() as directory,
                        patch.object(TELEMETRY_VERIFIER.base_verifier, "run_command") as command,
                    ):
                        with self.assertRaisesRegex(
                            TELEMETRY_VERIFIER.VerificationError,
                            "simulator changes CAN wrapper control literal",
                        ):
                            TELEMETRY_VERIFIER.build_and_run_dynamic_harness(
                                changed,
                                Path(directory),
                                layout=layout,
                                parsed_by_unit=parsed,
                                composed_image=image,
                            )
                        command.assert_not_called()
        original = parsed["wrappers"]
        for pc, text, message in (
            (0x104, "jsr @r2", "unbound CAN wrapper call"),
            (0x108, "rte", "unsupported CAN wrapper transfer"),
        ):
            altered = dict(parsed)
            altered["wrappers"] = assembly_model.ParsedSource(
                original.path,
                original.labels,
                tuple(
                    assembly_model.SourceStatement(
                        row.line_number,
                        row.address,
                        row.kind,
                        text if row.address == pc else row.text,
                        row.size,
                    )
                    for row in original.statements
                ),
            )
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(TELEMETRY_VERIFIER.VerificationError, message),
            ):
                TELEMETRY_VERIFIER.require_wrapper_coverage(
                    main + knock + startup + control_records, image, layout, altered, invokes
                )
        changed = bytearray(image)
        changed[0x300:0x302] = (0x002B).to_bytes(2, "big")
        altered = [(pc, 0x002B if pc == 0x300 else word, delay) for pc, word, delay in main]
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "unsupported transfer in active CAN wrapper frame"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                altered + knock + startup + control_records, changed, layout, parsed, invokes
            )

    def test_can_control_requires_each_caller_return_pc_with_global_coverage_preserved(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        full = main + knock + startup + [row for trace in controls.values() for row in trace]
        dropped = (
            main
            + knock
            + startup
            + [row for key, trace in controls.items() if key != (0x240, False) for row in trace]
        )
        self.assertEqual({row[0] for row in full}, {row[0] for row in dropped})
        edges = lambda rows: {
            (pc, rows[index + 1][0])
            for index, (pc, word, delay) in enumerate(rows[:-1])
            if pc in (0x200, 0x398)
        }
        self.assertEqual(edges(full), edges(dropped))
        self.assertEqual(
            TELEMETRY_VERIFIER.require_wrapper_coverage(full, image, layout, parsed, invokes)[
                "config_return_paths"
            ],
            4,
        )
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError,
            "uncovered CAN config return 0x00000240->0x000003a6->0x00000244",
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(dropped, image, layout, parsed, invokes)
        direct = [(0x4000, 0x400B, 0), (0x4002, 9, 1), (0x398, 0x8904, 0)]
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "unbound CAN config caller"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                direct + full, image, layout, parsed, invokes
            )
        wrong_return = list(controls[0x240, False])
        index = next(index for index, row in enumerate(wrong_return) if row[0] == 0x3A6)
        wrong_return[index : index + 2] = [(0x300, 11, 0), (0x302, 9, 1)]
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "unsupported CAN config return path"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                wrong_return + full, image, layout, parsed, invokes
            )

    def test_can_control_rejects_wrong_bt_bra_and_bsr_successors(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        for pc, target, message in (
            (0x240, 0x3A4, "executed CAN callee"),
            (0x39C, 0x3A6, "executed CAN BRA successor"),
            (0x398, 0x39C, "executed CAN conditional successor"),
        ):
            altered = list(controls[0x240, True])
            index = next(index for index, row in enumerate(altered) if row[0] == pc)
            next_index = index + (1 if pc == 0x398 else 2)
            altered[next_index] = (target, int.from_bytes(image[target : target + 2], "big"), 0)
            records = (
                main
                + knock
                + startup
                + altered
                + [row for key, trace in controls.items() if key != (0x240, True) for row in trace]
            )
            with (
                self.subTest(pc=hex(pc)),
                self.assertRaisesRegex(TELEMETRY_VERIFIER.VerificationError, message),
            ):
                TELEMETRY_VERIFIER.require_wrapper_coverage(records, image, layout, parsed, invokes)

    def test_can_margin_region_preserves_origin_and_excludes_other_capture_entries(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        records = main + knock + startup + [row for trace in controls.values() for row in trace]
        require = lambda rows: TELEMETRY_VERIFIER.require_wrapper_coverage(
            rows, image, layout, parsed, invokes
        )
        self.assertEqual(require(records)["entries"], 15)
        self.assertFalse({0x3AA} & {row[0] for row in records})
        self.assertIn(0x390, {row[0] for row in records})
        self.assertIn(0x3C0, {row[0] for row in records})
        missing = (
            main
            + knock
            + startup
            + [row for key, trace in controls.items() if key[0] != 0x2B0 for row in trace]
        )
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "uncovered CAN wrapper entry 0x000002b0"
        ):
            require(missing)
        missing = (
            main
            + knock
            + startup
            + [row for key, trace in controls.items() if key != (0x2B0, True) for row in trace]
        )
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError,
            "uncovered CAN wrapper outcome 0x000002b6->0x000002bc",
        ):
            require(missing)
        trace = list(controls[0x2B0, True])
        trace[0:2] = [(0x350, 0x400B, 0), (0x352, 9, 1)]
        altered = bytearray(image)
        altered[0x350:0x354] = bytes.fromhex("400b0009")
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "origin is outside bound invoke code"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                trace + records, altered, layout, parsed, invokes
            )

    def test_can_margin_admission_binds_selected_words_and_call_pool_only(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        measured = {
            row.address
            for row in TELEMETRY_VERIFIER._measured_statements("capture", parsed["capture"], layout)
            if row.kind == "instruction"
        }
        callers = {
            address for address, _pool in TELEMETRY_VERIFIER._bounded_capture_callers(parsed)
        }
        for row in parsed["capture"].statements:
            changed = bytearray(image)
            changed[row.address] ^= 1
            with self.subTest(pc=hex(row.address)):
                if row.kind == "instruction" and row.address in measured:
                    with self.assertRaisesRegex(
                        TELEMETRY_VERIFIER.VerificationError,
                        "simulator changes CAN wrapper instruction",
                    ):
                        TELEMETRY_VERIFIER.require_wrapper_instruction_bytes(
                            changed, image, parsed, layout
                        )
                elif any(start <= row.address < start + 4 for start in callers):
                    with self.assertRaisesRegex(
                        TELEMETRY_VERIFIER.VerificationError,
                        "simulator changes bounded capture caller",
                    ):
                        TELEMETRY_VERIFIER.require_wrapper_instruction_bytes(
                            changed, image, parsed, layout
                        )
                elif row.kind == "long":
                    changed[row.address : row.address + 4] = (0x300).to_bytes(4, "big")
                    with (
                        tempfile.TemporaryDirectory() as directory,
                        patch.object(TELEMETRY_VERIFIER.base_verifier, "run_command") as command,
                    ):
                        with self.assertRaisesRegex(
                            TELEMETRY_VERIFIER.VerificationError,
                            "simulator changes CAN wrapper control literal",
                        ):
                            TELEMETRY_VERIFIER.build_and_run_dynamic_harness(
                                changed,
                                Path(directory),
                                layout=layout,
                                parsed_by_unit=parsed,
                                composed_image=image,
                            )
                        command.assert_not_called()
                else:
                    TELEMETRY_VERIFIER.require_wrapper_instruction_bytes(
                        changed, image, parsed, layout
                    )

    def test_can_margin_requires_actual_evaluator_target_and_its_return_site(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        full = main + knock + startup + [row for trace in controls.values() for row in trace]
        trace = list(controls[0x2B0, True])
        first = next(index for index, row in enumerate(trace) if row[0] == 0x310)
        changed = trace[:first] + [(0x300, 11, 0), (0x302, 9, 1)] + trace[first + 12 :]
        with self.assertRaisesRegex(TELEMETRY_VERIFIER.VerificationError, "executed CAN callee"):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                changed + full, image, layout, parsed, invokes
            )
        returned = next(index for index, row in enumerate(trace) if row[0] == 0x324)
        changed = trace[:returned] + [(0x300, 11, 0), (0x302, 9, 1)] + trace[returned + 2 :]
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "unsupported CAN evaluator return path"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                changed + full, image, layout, parsed, invokes
            )
        altered = bytearray(image)
        altered[0x310] ^= 1
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "CAN knock evaluator stand-in differs"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(full, altered, layout, parsed, invokes)

    def test_can_request_page_requires_harness_invoke_return(self):
        image, layout, parsed, invokes, main, knock, startup, controls = (
            self.can_wrapper_pc_fixture()
        )
        captured = []
        for take in (True, False):
            body = (
                (0x3C0, 0x3C2, 0x3C8, 0x3C8, 0x3CA, 0x3CC)
                if take
                else (0x3C0, 0x3C2, 0x3C4, 0x3C6, 0x3C8, 0x3C8, 0x3CA, 0x3CC)
            )
            delays = {0x3B2, 0x3CC} if take else {0x3B2, 0x3C6, 0x3CC}
            captured.append(
                [
                    (pc, int.from_bytes(image[pc : pc + 2], "big"), int(pc in delays))
                    for pc in (0x3B0, 0x3B2, *body, 0x3B4)
                ]
            )
        base = (
            main
            + knock
            + startup
            + [row for key, trace in controls.items() if key[0] != 0x3C0 for row in trace]
        )
        with self.assertRaisesRegex(
            TELEMETRY_VERIFIER.VerificationError, "uncovered CAN request invoke return 0x000003c0"
        ):
            TELEMETRY_VERIFIER.require_wrapper_coverage(
                base + [row for trace in captured for row in trace], image, layout, parsed, invokes
            )

    def _throttle_cluster_fixture(self):
        layout = layout_model.load_layout()
        stock = layout_model.validate_image(layout).data
        composed = bytearray(stock)
        for hook in layout.hooks:
            composed[hook.address : hook.address + hook.width] = hook.replacement.to_bytes(
                hook.width, "big"
            )
        reconstructed = bytearray(0x75C48 - VERIFIER.THROTTLE_CLUSTER_ORIGIN)
        for start, end in (
            *VERIFIER.THROTTLE_CLUSTER_WINDOWS,
            *((pc, pc + width) for pc, width in VERIFIER.THROTTLE_CLUSTER_POOLS),
        ):
            reconstructed[
                start - VERIFIER.THROTTLE_CLUSTER_ORIGIN : end - VERIFIER.THROTTLE_CLUSTER_ORIGIN
            ] = stock[start:end]
        offset = VERIFIER.THROTTLE_CLUSTER_BOUNDARY - VERIFIER.THROTTLE_CLUSTER_ORIGIN
        reconstructed[offset : offset + 4] = bytes.fromhex("a1da0009")
        return layout, stock, composed, reconstructed

    def test_throttle_cluster_rejects_instruction_and_operand_drift(self):
        layout, stock, composed, reconstructed = self._throttle_cluster_fixture()
        VERIFIER.require_throttle_cluster_bytes(stock, composed, reconstructed, layout)
        addresses = [
            (pc, "instructions")
            for start, end in VERIFIER.THROTTLE_CLUSTER_WINDOWS
            for pc in range(start, end, 2)
        ]
        addresses += [(pc, "pool") for pc, width in VERIFIER.THROTTLE_CLUSTER_POOLS]
        for name, original in (("stock", stock), ("composed", composed)):
            for pc, kind in addresses:
                changed = bytearray(original)
                changed[pc] ^= 1
                with (
                    self.subTest(image=name, pc=hex(pc)),
                    self.assertRaisesRegex(
                        VERIFIER.VerificationError, name + " " + kind + " differ"
                    ),
                ):
                    VERIFIER.require_throttle_cluster_bytes(
                        changed if name == "stock" else stock,
                        changed if name == "composed" else composed,
                        reconstructed,
                        layout,
                    )
        for offset in (0, 2):
            changed = bytearray(reconstructed)
            changed[0x7587A - VERIFIER.THROTTLE_CLUSTER_ORIGIN + offset] ^= 1
            with (
                self.subTest(boundary=offset),
                self.assertRaisesRegex(VERIFIER.VerificationError, "assembled boundary differs"),
            ):
                VERIFIER.require_throttle_cluster_bytes(stock, composed, changed, layout)

    def test_throttle_cluster_translation_preserves_windows_and_checks_final_stubs(self):
        layout, stock, composed, reconstructed = self._throttle_cluster_fixture()
        before = bytes(composed)
        VERIFIER.install_throttle_cluster_fixture(composed, reconstructed)
        allowed = (
            set(range(0x7587A, 0x7587E))
            | set(range(0x75958, 0x7595C))
            | set(range(0x75964, 0x75968))
        )
        self.assertLessEqual(
            {i for i, (a, b) in enumerate(zip(before, composed)) if a != b}, allowed
        )
        self.assertEqual(composed[0x75958:0x7595C], bytes.fromhex("0100128c"))
        self.assertEqual(composed[0x75964:0x75968], bytes.fromhex("01005d20"))
        self.assertEqual(composed[0x7587A:0x7587E], bytes.fromhex("a1da0009"))
        for pc in (0x7584E, 0x75C46, 0x7587A):

            def overlap(fixture, layout, pc=pc):
                fixture[pc : pc + 2] = b"\0\0"
                return 1

            with (
                patch.object(VERIFIER, "install_stock_return_stubs", overlap),
                self.subTest(pc=hex(pc)),
            ):
                with self.assertRaisesRegex(
                    VERIFIER.VerificationError, "throttle-cluster simulator"
                ):
                    VERIFIER.build_dynamic_fixture(
                        SimpleNamespace(data=before),
                        layout,
                        {},
                        throttle_reconstruction=reconstructed,
                    )

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_throttle_cluster_trace_requires_both_successors_and_real_delay_slots(self):
        _layout, _stock, fixture, reconstructed = self._throttle_cluster_fixture()
        VERIFIER.install_throttle_cluster_fixture(fixture, reconstructed)
        payload, parsed, old_invokes, taken, untaken = self.pc_fixture()
        fixture[: len(payload)] = payload
        rebase = lambda pc: pc + 0x10C000 if pc in old_invokes else pc
        invokes = {rebase(pc): word for pc, word in old_invokes.items()}
        base = [(rebase(pc), word, delay) for pc, word, delay in taken + untaken]

        def events(pcs):
            return [
                (
                    pc,
                    int.from_bytes(fixture[pc : pc + 2], "big"),
                    int(pc in (0x75878, 0x7587C, 0x75C46)),
                )
                for pc in pcs
            ]

        entry = [(0x110000, 0x400B, 0), (0x110002, 9, 1)]
        tail = events(range(0x75C32, 0x75C48, 2)) + [(0x110004, 9, 0)]
        sentinel = entry + events(range(0x7584E, 0x7587A, 2)) + tail
        enabled = entry + events(range(0x7584E, 0x75870, 2)) + events((0x7587A, 0x7587C)) + tail
        require = lambda records: VERIFIER.require_payload_coverage(
            records, fixture, parsed, invokes, throttle_cluster=True, composed_image=bytes(fixture)
        )
        result = require(base + sentinel + enabled)
        self.assertEqual(
            result["instructions"],
            9 + sum((end - start) // 2 for start, end in VERIFIER.THROTTLE_CLUSTER_WINDOWS),
        )
        self.assertEqual(result["fixture_boundary_instructions"], 2)
        self.assertEqual(result["outcomes"], 4)
        self.assertEqual(result["delay_slots"], 6)
        with self.assertRaisesRegex(
            VERIFIER.VerificationError, "uncovered branch outcome 0x0007586e->0x0007587a"
        ):
            require(base + sentinel)
        with self.assertRaisesRegex(VERIFIER.VerificationError, "uncovered entry 0x0007584e"):
            require(base)
        for pc in (0x75878, 0x75C46):
            records = [
                (address, word, 0 if address == pc else delay)
                for address, word, delay in base + sentinel + enabled
            ]
            with (
                self.subTest(pc=hex(pc)),
                self.assertRaisesRegex(VERIFIER.VerificationError, "missing executed delay slot"),
            ):
                require(records)

    def adapter_pc_fixture(self, *, local_adapter=None):
        original, parsed, invokes, taken, untaken = self.pc_fixture()
        image = bytearray(original.ljust(0x500, b"\0"))
        regions, units = {}, {}
        for key, pc in (("startup_wrapper", 0x100), ("limiter_commit", 0x200)):
            regions[key] = SimpleNamespace(entry=pc, span=SimpleNamespace(start=pc, end=pc + 0x10))
            units[key] = SimpleNamespace(code_regions=(key,))
        helper = 0x220
        parsed["adapter_select_helper"] = assembly_model.ParsedSource(
            Path("helper.s"),
            {},
            (
                assembly_model.SourceStatement(1, helper, "instruction", "jmp @r3", 2),
                assembly_model.SourceStatement(2, helper + 2, "instruction", "nop", 2),
            ),
        )
        image[helper : helper + 4] = bytes.fromhex("432b0009")
        regions["adapter_select_helper"] = SimpleNamespace(
            entry=helper, span=SimpleNamespace(start=helper, end=helper + 4)
        )
        units["adapter_select_helper"] = SimpleNamespace(code_regions=("adapter_select_helper",))
        names = (
            "overrun_adapter",
            "ignition_adapter",
            "fuel_compensation_adapter",
            "cvtc_target_adapter",
            "full_dfco_adapter",
            "idle_ignition_adapter",
        )
        if local_adapter:
            names += (local_adapter,)
        traces = {}

        def event(pc, delay=0):
            word = invokes[pc] if pc in invokes else int.from_bytes(image[pc : pc + 2], "big")
            return pc, word, delay

        for number, name in enumerate(names):
            entry, stock = 0x240 + number * 0x20, 0x340 + number * 4
            key = "lookup_adapters" if number < 4 else name
            if name == "secondary_cvtc_target_adapter":
                key = "secondary_cvtc_adapter"
            region = SimpleNamespace(
                entry=entry, span=SimpleNamespace(start=entry, end=entry + 0x20)
            )
            regions[name] = region
            groups = list(units[key].code_regions) if key in units else []
            units[key] = SimpleNamespace(code_regions=tuple(groups + [name]))

            def mov_long(pc, pool, register):
                return 0xD000 | register << 8 | (pool - ((pc + 4) & ~3)) // 4

            rows = [
                (entry, mov_long(entry, entry + 0x10, 3), "mov.l @(stock,pc),r3"),
                (entry + 2, 0x8901, "bt tail"),
                (entry + 4, 0x432B, "jmp @r3"),
                (entry + 6, 9, "nop"),
            ]
            if name == "idle_ignition_adapter":
                rows += [
                    (entry + 8, mov_long(entry + 8, entry + 0x14, 0), "mov.l @(helper,pc),r0"),
                    (entry + 10, 0x402B, "jmp @r0"),
                    (entry + 12, 9, "nop"),
                ]
            elif name == local_adapter:
                rows += [(entry + 8, 0x432B, "jmp @r3"), (entry + 10, 9, "nop")]
            else:
                rows += [
                    (entry + 8, 0xA000 | ((helper - (entry + 12)) // 2 & 0xFFF), "bra helper"),
                    (entry + 10, 9, "nop"),
                ]
            for pc, word, text in rows:
                image[pc : pc + 2] = word.to_bytes(2, "big")
            image[entry + 0x10 : entry + 0x14] = stock.to_bytes(4, "big")
            image[entry + 0x14 : entry + 0x18] = helper.to_bytes(4, "big")
            image[stock : stock + 4] = VERIFIER.RETURN_STUB
            statements = tuple(
                assembly_model.SourceStatement(index, pc, "instruction", text, 2)
                for index, (pc, word, text) in enumerate(rows)
            )
            statements += (assembly_model.SourceStatement(20, entry + 0x10, "long", hex(stock), 4),)
            if name == "idle_ignition_adapter":
                statements += (
                    assembly_model.SourceStatement(21, entry + 0x14, "long", hex(helper), 4),
                )
            carried = parsed[key].statements if key in parsed else ()
            labels = dict(parsed[key].labels) if key in parsed else {}
            # Separate pool labels per region preserve the multiple-entry unit.
            unique = name + "_stock"
            statements = tuple(
                assembly_model.SourceStatement(
                    row.line_number,
                    row.address,
                    row.kind,
                    row.text.replace("@(stock,pc)", "@(" + unique + ",pc)").replace(
                        "bt tail", "bt " + name + "_tail"
                    ),
                    row.size,
                )
                for row in statements
            )
            labels.update({unique: entry + 0x10, name + "_tail": entry + 8, "helper": helper})
            if name == "idle_ignition_adapter":
                labels["helper"] = entry + 0x14
            parsed[key] = assembly_model.ParsedSource(Path(key), labels, carried + statements)
            prefix = [event(0x4000), event(0x4002, 1), event(entry), event(entry + 2)]
            suffix = [event(stock), event(stock + 2, 1), event(0x4004)]
            passthrough = prefix + [event(entry + 4), event(entry + 6, 1)] + suffix
            if name == "idle_ignition_adapter":
                selected = prefix + [event(entry + 8), event(entry + 10), event(entry + 12, 1)]
            elif name == local_adapter:
                selected = prefix + [event(entry + 8), event(entry + 10, 1)]
            else:
                selected = prefix + [event(entry + 8), event(entry + 10, 1)]
            if name != local_adapter:
                selected += [event(helper), event(helper + 2, 1)]
            selected += suffix
            traces[entry] = passthrough + selected
        layout = SimpleNamespace(
            code_region_by_key=regions,
            assembly_unit_by_key=units,
            eeprom_persistence=None,
        )
        return image, parsed, invokes, taken + untaken, traces, layout

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_declared_local_adapters_require_their_tail_paths(self):
        for key, region in (
            ("secondary_cvtc_adapter", "secondary_cvtc_target_adapter"),
            ("ignition_state_adapter", "ignition_state_adapter"),
        ):
            with self.subTest(unit=key):
                image, parsed, invokes, base, traces, layout = self.adapter_pc_fixture(
                    local_adapter=region
                )
                records = base + [row for trace in traces.values() for row in trace]
                result = VERIFIER.require_payload_coverage(
                    records,
                    image,
                    parsed,
                    invokes,
                    adapter_layout=layout,
                    composed_image=bytes(image),
                )
                self.assertEqual(result["entries"], len(layout.code_region_by_key))
                missing = base + [
                    row for entry, trace in traces.items() if entry != 0x300 for row in trace
                ]
                with self.assertRaisesRegex(
                    VERIFIER.VerificationError, "uncovered entry 0x00000300"
                ):
                    VERIFIER.require_payload_coverage(
                        missing,
                        image,
                        parsed,
                        invokes,
                        adapter_layout=layout,
                        composed_image=bytes(image),
                    )
                for previous, successor, reason in (
                    (0x308, 0x340, "executed adapter JMP"),
                    (0x358, 0x4000, "executed return"),
                ):
                    changed = list(records)
                    index = next(index for index, row in enumerate(changed) if row[0] == previous)
                    word = (
                        invokes[successor]
                        if successor in invokes
                        else int.from_bytes(image[successor : successor + 2], "big")
                    )
                    changed[index + 2] = (successor, word, 0)
                    with (
                        self.subTest(previous=hex(previous)),
                        self.assertRaisesRegex(VERIFIER.VerificationError, reason),
                    ):
                        VERIFIER.require_payload_coverage(
                            changed,
                            image,
                            parsed,
                            invokes,
                            adapter_layout=layout,
                            composed_image=bytes(image),
                        )
                missing_origin = missing + traces[0x300][2:]
                with self.assertRaisesRegex(
                    VERIFIER.VerificationError, "adapter lacks its originating invoke frame"
                ):
                    VERIFIER.require_payload_coverage(
                        missing_origin,
                        image,
                        parsed,
                        invokes,
                        adapter_layout=layout,
                        composed_image=bytes(image),
                    )
                del parsed[key]
                with self.assertRaisesRegex(
                    VERIFIER.VerificationError, f"missing typed map unit: {key}"
                ):
                    VERIFIER.require_map_fixture_bindings(image, image, parsed, layout)

    def _relocated_map_fixture(self, rom="JK00C"):
        target = runtime_targets.load_runtime_target(rom)
        parsed = assembly_model.validate_assembly_sources(target.map_layout)
        composition = VERIFIER.composer.compose(
            layout=target.map_layout, image=target.stock_image, blobs=dict(target.map_payloads)
        )
        fixture = bytearray(composition.data)
        VERIFIER.relocate_assembly_ram_literals(fixture, parsed)
        return target, parsed, composition.data, fixture

    def test_dual_cvtc_binding_allows_declared_ram_aliases_and_binds_secondary_words(self):
        for rom in ("JK00C", "JK00D"):
            target, parsed, composed, fixture = self._relocated_map_fixture(rom)
            VERIFIER.require_map_fixture_bindings(fixture, composed, parsed, target.map_layout)
            self.assertNotEqual(fixture, composed)
            entry = target.map_layout.code_region_by_key["secondary_cvtc_target_adapter"].entry
            fixture[entry] ^= 1
            with self.assertRaisesRegex(
                VERIFIER.VerificationError, "simulator changes payload instruction"
            ):
                VERIFIER.require_map_fixture_bindings(fixture, composed, parsed, target.map_layout)

    def test_native_curve_binding_allows_ram_aliases_and_binds_limiter_and_pool_2(self):
        for rom in ("JK78C", "1ND0A", "1ND3B"):
            target, parsed, composed, fixture = self._relocated_map_fixture(rom)
            VERIFIER.require_map_fixture_bindings(fixture, composed, parsed, target.map_layout)
            self.assertNotEqual(fixture, composed)
            sites = [
                parsed["limiter_commit"].labels["fuel_cap_copy_loop"],
                parsed["limiter_commit"].labels["fuel_curve_copy_loop"],
                target.map_layout.code_region_by_key["idle_ignition_pool_2_adapter"].entry,
            ]
            if "ignition_state_adapter" in parsed:
                sites.append(target.map_layout.code_region_by_key["ignition_state_adapter"].entry)
            for entry in sites:
                changed = bytearray(fixture)
                changed[entry] ^= 1
                with (
                    self.subTest(rom=rom, entry=hex(entry)),
                    self.assertRaisesRegex(
                        VERIFIER.VerificationError, "simulator changes payload instruction"
                    ),
                ):
                    VERIFIER.require_map_fixture_bindings(
                        changed, composed, parsed, target.map_layout
                    )

    def test_control_pool_mutations_with_unchanged_opcodes_refuse_before_commands(self):
        for rom in ("JK00C", "JK00D", "JK78C", "1ND0A", "1ND3B"):
            target, parsed, composed, fixture = self._relocated_map_fixture(rom)
            sites = []
            for key, transfer in (
                ("startup_wrapper", "jsr @r0"),
                ("idle_ignition_adapter", "jmp @r0"),
            ):
                unit = parsed[key]
                row = next(
                    row
                    for row in unit.statements
                    if row.kind == "instruction" and row.text == transfer
                )
                sites.append((key, unit, unit.statement_by_address[row.address - 2]))
            if "ignition_state_adapter" in parsed:
                unit_key = region_key = "ignition_state_adapter"
            elif rom == "JK78C":
                unit_key, region_key = "lookup_adapters", "idle_ignition_pool_2_adapter"
            else:
                unit_key, region_key = "secondary_cvtc_adapter", "secondary_cvtc_target_adapter"
            unit = parsed[unit_key]
            entry = target.map_layout.code_region_by_key[region_key].entry
            sites.append((f"{region_key} R3", unit, unit.statement_by_address[entry]))
            base = RUNTIME_VERIFIER.base_verifier
            with tempfile.TemporaryDirectory() as directory:
                build = Path(directory)
                for name, unit, load in sites:
                    pool = unit.labels[
                        assembly_model.PC_RELATIVE_RE.fullmatch(load.text).group("label")
                    ]
                    changed = bytearray(fixture)
                    changed[pool + 3] ^= 2
                    self.assertEqual(
                        changed[load.address : load.address + 2],
                        fixture[load.address : load.address + 2],
                    )
                    with (
                        self.subTest(rom=rom, operand=name),
                        patch.object(base, "run_command") as command,
                    ):
                        with self.assertRaisesRegex(
                            RUNTIME_VERIFIER.VerificationError,
                            f"{rom} map binding: map ROM control pool differs",
                        ):
                            RUNTIME_VERIFIER._compile_and_run(
                                target,
                                "map-switching",
                                build / "source.c",
                                build / "rom.o",
                                [build / "invoke.o"],
                                build,
                                "semantic marker",
                                map_parsed=parsed,
                                fixture=changed,
                                composed_image=composed,
                            )
                        command.assert_not_called()

    def test_measured_relocated_map_has_no_marker_only_fallback_without_binding_context(self):
        for rom in ("JK00C", "JK00D", "JK78C", "1ND0A", "1ND3B"):
            target = SimpleNamespace(rom=rom)
            with patch.object(RUNTIME_VERIFIER.base_verifier, "run_command") as command:
                with self.assertRaisesRegex(
                    RUNTIME_VERIFIER.VerificationError,
                    f"{rom} map coverage requires typed/composed/fixture context",
                ):
                    RUNTIME_VERIFIER._compile_and_run(
                        target,
                        "map-switching",
                        Path("source.c"),
                        Path("rom.o"),
                        [Path("invoke.o")],
                        Path("."),
                        "semantic marker",
                    )
                command.assert_not_called()

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_canonical_control_pool_mutation_refuses_before_commands(self):
        image, parsed, _, _, _ = self.pc_fixture()
        changed = bytearray(image)
        changed[0x113] ^= 2
        layout = SimpleNamespace(
            assembly_unit_by_key={key: SimpleNamespace(code_regions=()) for key in parsed}
        )
        with patch.object(VERIFIER, "run_command") as command:
            with self.assertRaisesRegex(VERIFIER.VerificationError, "map ROM control pool differs"):
                VERIFIER.build_and_run_dynamic_harness(
                    changed, Path("."), parsed_by_unit=parsed, composed_image=image, layout=layout
                )
            command.assert_not_called()

    def test_measured_relocated_map_dispatch_rejects_marker_only_and_wrong_rom_terminals(self):
        for rom in ("JK00C", "JK00D", "JK78C", "1ND0A", "1ND3B"):
            other = (
                "1ND3B"
                if rom == "1ND0A"
                else "1ND0A"
                if rom == "1ND3B"
                else "JK00D"
                if rom == "JK00C"
                else "JK00C"
            )
            for terminal in (
                "VQ_SH_ELF_MAP_SWITCHING status=PASS ",
                f"VQ_SH_ELF_RUNTIME_MAP_COVERAGE status=PASS rom={other} ",
            ):
                variant = (
                    "sh7059-1nd"
                    if rom in ("1ND0A", "1ND3B")
                    else "sh7058-jk78"
                    if rom == "JK78C"
                    else "dual-cvtc"
                )
                target = SimpleNamespace(
                    rom=rom,
                    map_layout=SimpleNamespace(variant=variant),
                    telemetry_layout=None,
                )
                with (
                    patch.object(RUNTIME_VERIFIER, "_build_rom_object", return_value=Path("rom.o")),
                    patch.object(
                        RUNTIME_VERIFIER,
                        "_build_invoke_objects",
                        return_value=(Path("invoke.o"), Path("exception.o")),
                    ),
                    patch.object(
                        RUNTIME_VERIFIER, "_render_harness", return_value=Path("source.c")
                    ),
                    patch.object(RUNTIME_VERIFIER, "_compile_and_run", return_value=terminal),
                ):
                    with self.assertRaisesRegex(
                        RUNTIME_VERIFIER.VerificationError, "lacks its measured coverage terminal"
                    ):
                        RUNTIME_VERIFIER._run_harnesses(
                            target, b"fixture", Path("."), map_parsed={}, composed_image=b"fixture"
                        )

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_adapter_coverage_binds_multiple_entries_and_tail_returns(self):
        image, parsed, invokes, base, traces, layout = self.adapter_pc_fixture()
        records = base + [row for trace in traces.values() for row in trace]
        result = VERIFIER.require_payload_coverage(
            records, image, parsed, invokes, adapter_layout=layout, composed_image=bytes(image)
        )
        self.assertEqual(result["entries"], len(layout.code_region_by_key))
        self.assertEqual(
            result["instructions"],
            sum(row.kind == "instruction" for unit in parsed.values() for row in unit.statements),
        )
        for omitted, message in (
            (None, "uncovered entry 0x00000220"),
            (0x260, "uncovered entry 0x00000260"),
        ):
            records = base + [
                row
                for entry, trace in traces.items()
                if omitted is not None and entry != omitted
                for row in trace
            ]
            with (
                self.subTest(omitted=omitted),
                self.assertRaisesRegex(VERIFIER.VerificationError, message),
            ):
                VERIFIER.require_payload_coverage(
                    records,
                    image,
                    parsed,
                    invokes,
                    adapter_layout=layout,
                    composed_image=bytes(image),
                )

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_adapter_coverage_rejects_wrong_tail_targets_and_continuations(self):
        image, parsed, invokes, base, traces, layout = self.adapter_pc_fixture()
        records = base + [row for trace in traces.values() for row in trace]
        # Mutate real successor records to other byte-bound PCs, not arbitrary opcodes.
        for previous, target, message in (
            (0x244, 0x344, "executed adapter JMP"),
            (0x248, 0x222, "executed BRA successor"),
            (0x220, 0x344, "executed adapter JMP"),
            (0x340, 0x4002, "executed return"),
        ):
            changed = list(records)
            index = next(index for index, row in enumerate(changed) if row[0] == previous)
            word = (
                invokes[target]
                if target in invokes
                else int.from_bytes(image[target : target + 2], "big")
            )
            changed[index + 2] = (target, word, 0)
            with (
                self.subTest(previous=hex(previous)),
                self.assertRaisesRegex(VERIFIER.VerificationError, message),
            ):
                VERIFIER.require_payload_coverage(
                    changed,
                    image,
                    parsed,
                    invokes,
                    adapter_layout=layout,
                    composed_image=bytes(image),
                )
        changed = bytearray(image)
        changed[0x250:0x254] = (0x344).to_bytes(4, "big")
        with self.assertRaisesRegex(VERIFIER.VerificationError, "map ROM control pool differs"):
            VERIFIER.require_payload_coverage(
                records,
                changed,
                parsed,
                invokes,
                adapter_layout=layout,
                composed_image=bytes(image),
            )
        direct_helper = [(0x4000, 0x400B, 0), (0x4002, 9, 1), (0x220, 0x432B, 0)]
        with self.assertRaisesRegex(VERIFIER.VerificationError, "originating invoke frame"):
            VERIFIER.require_payload_coverage(
                direct_helper,
                image,
                parsed,
                invokes,
                adapter_layout=layout,
                composed_image=bytes(image),
            )

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_adapter_coverage_rejects_unsupported_r3_and_jump_forms(self):
        image, parsed, invokes, base, traces, layout = self.adapter_pc_fixture()
        original = parsed["idle_ignition_adapter"]
        for address, text, message in (
            (0x2E0, "mov.l @(idle_ignition_adapter_stock,pc),r2", "entry R3 binding"),
            (0x2E4, "mov r0,r3", "unsupported adapter R3 use"),
            (0x2EA, "jmp @r2", "unsupported adapter JMP"),
        ):
            changed = dict(parsed)
            changed["idle_ignition_adapter"] = assembly_model.ParsedSource(
                original.path,
                original.labels,
                tuple(
                    assembly_model.SourceStatement(
                        row.line_number,
                        row.address,
                        row.kind,
                        text if row.address == address else row.text,
                        row.size,
                    )
                    for row in original.statements
                ),
            )
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(VERIFIER.VerificationError, message),
            ):
                VERIFIER.require_payload_coverage(
                    base,
                    image,
                    changed,
                    invokes,
                    adapter_layout=layout,
                    composed_image=bytes(image),
                )

    @staticmethod
    def pc_fixture():
        """Model two payload units; callers explicitly isolate this test scope."""
        image = bytearray(0x300)
        rows = {
            "startup_wrapper": (
                (0x100, 0xD003, "mov.l @(callee,pc),r0"),
                (0x102, 0x400B, "jsr @r0"),
                (0x104, 9, "nop"),
                (0x106, 11, "rts"),
                (0x108, 9, "nop"),
            ),
            "limiter_commit": (
                (0x200, 0x8B00, "bf done"),
                (0x202, 9, "nop"),
                (0x204, 11, "rts"),
                (0x206, 9, "nop"),
            ),
        }
        parsed = {}
        for key, instructions in rows.items():
            for address, word, _text in instructions:
                image[address : address + 2] = word.to_bytes(2, "big")
            statements = tuple(
                assembly_model.SourceStatement(index, address, "instruction", text, 2)
                for index, (address, word, text) in enumerate(instructions)
            )
            if key == "startup_wrapper":
                image[0x110:0x114] = (0x200).to_bytes(4, "big")
                statements += (assembly_model.SourceStatement(6, 0x110, "long", "0x200", 4),)
            parsed[key] = assembly_model.ParsedSource(
                Path(key), {"done": 0x204, "callee": 0x110}, statements
            )
        invokes = {0x4000: 0x400B, 0x4002: 9, 0x4004: 9}
        prefix = [
            (0x4000, 0x400B, 0),
            (0x4002, 9, 1),
            (0x100, 0xD003, 0),
            (0x102, 0x400B, 0),
            (0x104, 9, 1),
            (0x200, 0x8B00, 0),
        ]
        suffix = [(0x204, 11, 0), (0x206, 9, 1), (0x106, 11, 0), (0x108, 9, 1), (0x4004, 9, 0)]
        return bytes(image), parsed, invokes, prefix + suffix, prefix + [(0x202, 9, 0)] + suffix

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_pc_coverage_requires_both_actual_branch_outcomes(self):
        image, parsed, invokes, taken, untaken = self.pc_fixture()
        covered = VERIFIER.require_payload_coverage(
            taken + untaken, image, parsed, invokes, composed_image=bytes(image)
        )
        self.assertEqual(
            covered, dict(entries=2, instructions=9, outcomes=2, delay_slots=3, call_return_paths=2)
        )
        with self.assertRaisesRegex(
            VERIFIER.VerificationError, "uncovered branch outcome 0x00000200->0x00000202"
        ):
            VERIFIER.require_payload_coverage(
                taken, image, parsed, invokes, composed_image=bytes(image)
            )

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_pc_coverage_rejects_wrong_opcode_delay_and_return(self):
        image, parsed, invokes, taken, untaken = self.pc_fixture()
        mutations = (
            (2, (0x100, 9, 0), "executed opcode differs"),
            (4, (0x104, 9, 0), "missing executed delay slot"),
            (5, (0x210, 0x8B00, 0), "executed call"),
            (8, (0x100, 0xD003, 0), "executed return"),
        )
        for index, replacement, error in mutations:
            records = list(taken + untaken)
            records[index] = replacement
            with (
                self.subTest(error=error),
                self.assertRaisesRegex(VERIFIER.VerificationError, error),
            ):
                VERIFIER.require_payload_coverage(
                    records, image, parsed, invokes, composed_image=bytes(image)
                )

    @patch.object(VERIFIER, "PC_COVERAGE_UNITS", ("startup_wrapper", "limiter_commit"))
    def test_pc_coverage_names_an_omitted_payload_entry(self):
        image, parsed, invokes, taken, untaken = self.pc_fixture()
        records = [*taken[:2], (0x200, 0x8B00, 0), *taken[6:8], taken[-1]]
        with self.assertRaisesRegex(VERIFIER.VerificationError, "uncovered entry 0x00000100"):
            VERIFIER.require_payload_coverage(
                records, image, parsed, invokes, composed_image=bytes(image)
            )

    def test_pc_trace_requires_a_complete_consistent_stream(self):
        record = "pc=00000100 opcode=0009 delay=0\n"
        complete = "VQ_SH_PC_TRACE version=1\n" + record + "VQ_SH_PC_TRACE end=complete records=1\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trace"
            path.write_text(complete)
            self.assertEqual(VERIFIER.read_pc_trace(path), [(0x100, 9, 0)])
            for text in (
                complete.replace("records=1", "records=2"),
                complete.rsplit("VQ_SH_PC_TRACE end", 1)[0],
                complete + record,
                complete.replace("delay=0", "delay=2"),
            ):
                path.write_text(text)
                with self.subTest(text=text), self.assertRaises(VERIFIER.VerificationError):
                    VERIFIER.read_pc_trace(path)


if __name__ == "__main__":
    unittest.main()
