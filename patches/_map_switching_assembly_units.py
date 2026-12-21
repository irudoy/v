"""Per-unit ABI and literal validators for map-switching SH-2E assembly slices."""

from __future__ import annotations

import re

from patches._map_switching_assembly_literals import (
    _expected_long_literals,
    _hook_stock_for_adapter,
)
from patches._map_switching_assembly_parse import (
    ALLOWED_REGISTERS,
    CONTROL_RE,
    REGISTER_RE,
    _instruction_texts,
    _number,
    _word_literals,
)
from patches.map_switching_layout import VQ37_VARIANTS


def _validate_registers_and_control_flow(
    parsed, helper_entry, *, allowed_jump_registers=("r3",)
):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    for index, statement in enumerate(instructions):
        text = statement.text.lower()
        registers = set(REGISTER_RE.findall(text))
        forbidden = registers - ALLOWED_REGISTERS
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: protected "
                f"registers used: {', '.join(sorted(forbidden))}"
            )
        control = CONTROL_RE.match(text)
        if not control:
            continue
        mnemonic = control.group(1)
        if mnemonic in {"bsr", "jsr", "rts"}:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: "
                f"{mnemonic} changes the adapter call contract"
            )
        if mnemonic == "bra":
            operand = text.split(None, 1)[1]
            if _number(operand) != helper_entry:
                raise ValueError(
                    f"{parsed.path}:{statement.line_number}: "
                    "external branch does not target the shared helper"
                )
            if index + 1 >= len(instructions) or (
                instructions[index + 1].text.lower() != "nop"
            ):
                raise ValueError(
                    f"{parsed.path}:{statement.line_number}: "
                    "BRA delay slot is not NOP"
                )
        elif mnemonic == "jmp":
            if text not in {
                f"jmp @{register}" for register in allowed_jump_registers
            }:
                raise ValueError(
                    f"{parsed.path}:{statement.line_number}: "
                    "tail jump uses an unapproved register"
                )
            if index + 1 >= len(instructions) or (
                instructions[index + 1].text.lower() != "nop"
            ):
                raise ValueError(
                    f"{parsed.path}:{statement.line_number}: "
                    "JMP delay slot is not NOP"
                )


def _validate_limiter_commit(parsed, variant="single-cvtc"):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {f"r{number}" for number in range(8)} | {"sr"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: limiter commit "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    if texts[0] != "stc sr,r7" or texts[-2:] != ["rts", "nop"]:
        raise ValueError(
            f"{parsed.path}: limiter commit does not save SR first and "
            "return through RTS/NOP"
        )
    if any(text.startswith(("jsr ", "bsr ")) for text in texts):
        raise ValueError(f"{parsed.path}: limiter commit must be a leaf")
    try:
        mask = texts.index("ldc r0,sr")
        publish = texts.index("mov.b r4,@r5")
        restore = texts.index("ldc r7,sr")
    except ValueError as error:
        raise ValueError(
            f"{parsed.path}: limiter commit lacks mask/publish/restore"
        ) from error
    stores = [
        index
        for index, text in enumerate(texts)
        if re.match(r"^mov\.[bwl]\s+r[0-7],@", text)
    ]
    if not stores or not mask < stores[0] <= stores[-1] == publish < restore:
        raise ValueError(
            f"{parsed.path}: runtime writes are outside the SR-protected "
            "publication interval"
        )
    if texts.count("mov.b r4,@r5") != 1:
        raise ValueError(
            f"{parsed.path}: active index must be published exactly once"
        )
    if variant in VQ37_VARIANTS:
        if (
            texts.count("mov.w @r2,r0") != 1
            or texts.count("mov.w r0,@r5") != 1
            or texts.count("mov #0x2,r1") != 1
            or texts.count("mov #0x10,r1") != 1
            or texts.count("mov.w @r2+,r6") != 2
            or texts.count("mov.w r6,@r5") != 2
            or texts.count("dt r1") != 2
            or "fuel_cap_copy_loop" not in parsed.labels
            or "fuel_curve_copy_loop" not in parsed.labels
            or "fuel_cap_pointer_table" not in parsed.labels
            or "fuel_curve_pointer_table" not in parsed.labels
            or "fuel_cap_shadow" not in parsed.labels
            or "fuel_curve_shadow" not in parsed.labels
        ):
            raise ValueError(
                f"{parsed.path}: VQ37 limiter must atomically commit the "
                "native fuel caps, both eight-point curves, and one "
                "throttle scalar"
            )
    elif (
        "mov.w @r2+,r0" not in texts
        or "mov.w @r5+,r0" not in texts
        or any(text.startswith("mov.l @r2") for text in texts)
    ):
        raise ValueError(
            f"{parsed.path}: the 2-byte-aligned fuel cluster must use "
            "word copies"
        )


def _validate_startup_wrapper(parsed, layout):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {"r0", "r1", "r4", "r15", "pr"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: startup wrapper "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    if texts[0] != "sts.l pr,@-r15":
        raise ValueError(f"{parsed.path}: startup wrapper does not save PR")
    if texts[-3:] != ["lds.l @r15+,pr", "rts", "nop"]:
        raise ValueError(
            f"{parsed.path}: startup wrapper does not restore PR"
        )
    jsr_indexes = [
        index for index, text in enumerate(texts) if text == "jsr @r0"
    ]
    if layout.eeprom_persistence is not None:
        expected_calls = 5
    elif layout.cruise_free is not None:
        expected_calls = 3
    else:
        expected_calls = 2
    if len(jsr_indexes) != expected_calls or any(
        index + 1 >= len(texts) or texts[index + 1] != "nop"
        for index in jsr_indexes
    ):
        raise ValueError(
            f"{parsed.path}: startup calls need {expected_calls} JSR/NOP pairs"
        )
    if layout.eeprom_persistence is not None:
        if texts.count("mov #0x0,r0") != 1:
            raise ValueError(
                f"{parsed.path}: startup wrapper must select map 1 before "
                "the stock initializer on cold boot"
            )
    elif texts.count("mov #0x0,r0") != 1 or texts.count("mov #0x0,r4") != 1:
        raise ValueError(
            f"{parsed.path}: startup wrapper must select map 1 before "
            "and after the stock initializer"
        )
    try:
        preinitializer_store = texts.index("mov.b r0,@r1")
    except ValueError as error:
        raise ValueError(
            f"{parsed.path}: startup wrapper does not publish map 1 "
            "before the stock initializer"
        ) from error
    preinitializer_zero = texts.index("mov #0x0,r0")
    if layout.eeprom_persistence is not None:
        if not (
            preinitializer_zero < preinitializer_store < jsr_indexes[0]
            < jsr_indexes[1] < jsr_indexes[2]
            < jsr_indexes[3] < jsr_indexes[4]
        ):
            raise ValueError(
                f"{parsed.path}: cold/warm startup publication/commit order differs"
            )
    else:
        commit_zero = texts.index("mov #0x0,r4")
        if not (
            preinitializer_zero < preinitializer_store < jsr_indexes[0]
            < commit_zero < jsr_indexes[1]
        ):
            raise ValueError(
                f"{parsed.path}: map-1 startup publication/commit order differs"
            )


def _validate_selector_host(parsed, layout):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {f"r{number}" for number in range(8)} | {"r15", "pr"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: selector host "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    if texts[0] != "sts.l pr,@-r15":
        raise ValueError(f"{parsed.path}: selector host does not save PR")
    if texts[-3:] != ["lds.l @r15+,pr", "rts", "nop"]:
        raise ValueError(f"{parsed.path}: selector host does not restore PR")
    jsr_indexes = [
        index for index, text in enumerate(texts) if text == "jsr @r0"
    ]
    expected_calls = 5 if layout.cruise_free is not None else 3
    if len(jsr_indexes) != expected_calls or any(
        index + 1 >= len(texts) or texts[index + 1] != "nop"
        for index in jsr_indexes
    ):
        raise ValueError(
            f"{parsed.path}: selector host calls need {expected_calls} JSR/NOP pairs"
        )
    if layout.cruise_free is None and texts.count("mov.b r0,@r1") != 1:
        raise ValueError(
            f"{parsed.path}: diagnostic mirror must have one byte store"
        )


def _validate_feedback_wrapper(parsed):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {"r0", "r15", "pr"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: feedback wrapper "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    if texts[0] != "sts.l pr,@-r15":
        raise ValueError(f"{parsed.path}: feedback wrapper does not save PR")
    if texts[-3:] != ["lds.l @r15+,pr", "rts", "nop"]:
        raise ValueError(
            f"{parsed.path}: feedback wrapper does not restore PR"
        )
    jsr_indexes = [
        index for index, text in enumerate(texts) if text == "jsr @r0"
    ]
    if len(jsr_indexes) != 2 or any(
        index + 1 >= len(texts) or texts[index + 1] != "nop"
        for index in jsr_indexes
    ):
        raise ValueError(
            f"{parsed.path}: feedback calls need two JSR/NOP pairs"
        )


def _validate_feedback_engine(parsed, layout):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    has_cf = layout.cruise_free is not None
    allowed = {f"r{number}" for number in range(8)} | (
        {"r15", "pr"} if has_cf else set()
    )
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: feedback engine "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    if has_cf:
        if texts[0] != "sts.l pr,@-r15":
            raise ValueError(
                f"{parsed.path}: feedback engine does not save PR"
            )
        if texts[-3:] != ["lds.l @r15+,pr", "rts", "nop"]:
            raise ValueError(
                f"{parsed.path}: feedback engine does not restore PR"
            )
        jsr_indexes = [
            index for index, text in enumerate(texts) if text == "jsr @r0"
        ]
        if len(jsr_indexes) != 1:
            raise ValueError(
                f"{parsed.path}: feedback engine needs one JSR to cruise_free_feedback_ext"
            )
        if texts.count("mov.b r0,@r4") != 1:
            raise ValueError(
                f"{parsed.path}: MIL-only feedback engine must have one byte store"
            )
        mil_clear = (~layout.cruise_free.mil_mask) & 0xFF
        canonical_mil = (
            texts.count(f"and {mil_clear:#x},r0") == 1
            and texts.count(f"mov #{layout.cruise_free.mil_mask:#x},r0") == 1
        )
        preserving_mil = (
            texts.count(f"or {layout.cruise_free.mil_mask:#x},r0") == 1
            and texts.count(f"and {mil_clear:#x},r0") == 0
        )
        valid_mil = canonical_mil if layout.rom == "JK08A" else preserving_mil
        if not valid_mil:
            raise ValueError(
                f"{parsed.path}: MIL mask handling differs"
            )
    else:
        if any(text.startswith(("jsr ", "bsr ")) for text in texts):
            raise ValueError(f"{parsed.path}: feedback engine must be a leaf")
        if texts[-2:] != ["rts", "nop"]:
            raise ValueError(f"{parsed.path}: feedback engine lacks RTS/NOP")
        if texts.count("mov.b r0,@r4") != 1:
            raise ValueError(
                f"{parsed.path}: feedback status must have one byte store"
            )
        clear_mask = (~layout.feedback.status_mask) & 0xFF
        if texts.count(f"and {clear_mask:#x},r0") != 1:
            raise ValueError(
                f"{parsed.path}: feedback status clear mask differs"
            )
        if texts.count(
            f"mov #{layout.feedback.lamp_on_value:#x},r0"
        ) != 1:
            raise ValueError(
                f"{parsed.path}: feedback lamp-on value differs"
            )
        if layout.feedback.lamp_off_value != 0:
            raise ValueError(
                f"{parsed.path}: feedback lamp-off value must be zero"
            )
    config_address = parsed.labels.get("feedback_phase_counts")
    statement = parsed.statement_by_address.get(config_address)
    expected = (
        layout.feedback.payload_on_frames << 8
        | layout.feedback.payload_off_frames
    )
    if (
        config_address != layout.feedback.phase_counts_address
        or statement is None
        or statement.kind != "word"
        or _number(statement.text) != expected
    ):
        raise ValueError(
            f"{parsed.path}: feedback frame-count configuration differs"
        )


def _validate_cruise_free_selector(parsed, layout):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {f"r{number}" for number in range(8)} | {"r15", "pr"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: cruise_free_selector "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    if texts.count("mov.b r0,@r1") != 1:
        raise ValueError(
            f"{parsed.path}: diagnostic mirror must have one byte store"
        )
    cf = layout.cruise_free
    if parsed.labels.get("cf_validate_cfg_local") != cf.config.start + 0x2E8:
        raise ValueError(
            f"{parsed.path}: cf_validate_cfg_local anchor differs"
        )
    live_call = f"bsr 0x{cf.config.start + 0x51c:08x}"
    commit_call = f"bsr 0x{cf.config.start + 0x7c8:08x}"
    if (
        texts.count("jsr @r0") != 1
        or texts.count("bsr cf_validate_cfg_local") != 3
        or texts.count(live_call) != 1
        or texts.count(commit_call) != 1
    ):
        raise ValueError(
            f"{parsed.path}: cruise_free_selector call structure differs"
        )


def _validate_cruise_free_feedback(parsed, layout):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {f"r{number}" for number in range(8)} | {"r15", "pr", "macl"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: cruise_free_feedback "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    cf = layout.cruise_free
    if parsed.labels.get("cf_stationary_live") != cf.config.start + 0x51C:
        raise ValueError(
            f"{parsed.path}: cf_stationary_live anchor differs"
        )
    if parsed.labels.get("cf_accel_pressed") != cf.config.start + 0x55C:
        raise ValueError(
            f"{parsed.path}: cf_accel_pressed anchor differs"
        )
    val_call = f"bsr 0x{cf.config.start + 0x2E8:08x}"
    if (
        texts.count("jsr @r0") != 2
        or texts.count("bsr tach_override_apply") != 2
        or texts.count("bsr cf_tach_gate_check") != 2
        or texts.count(val_call) != 2
        or texts.count("bsr cf_stationary_live") != 2
        or texts.count("bsr cf_accel_pressed") != 1
    ):
        raise ValueError(
            f"{parsed.path}: cruise_free_feedback wrapper call structure differs"
        )
    if texts.count("mulu.w r0,r3") != 1 or texts.count("sts macl,r1") != 1:
        raise ValueError(
            f"{parsed.path}: tachometer wire multiplication differs"
        )
    words = _word_literals(parsed)
    if words.get("tach_wire_step") != 0x1F40:
        raise ValueError(
            f"{parsed.path}: tach_wire_step literal must be 0x1F40"
        )


def _validate_cruise_free_menu(parsed, layout):
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {f"r{number}" for number in range(8)} | {"r15", "pr"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: cruise_free_menu "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    cf = layout.cruise_free
    if parsed.labels.get("cf_commit_with_mil") != cf.config.start + 0x7C8:
        raise ValueError(
            f"{parsed.path}: cf_commit_with_mil anchor differs"
        )
    ascd_call = f"bsr 0x{cf.config.start + 0x3A0:08x}"
    live_call = f"bsr 0x{cf.config.start + 0x51c:08x}"
    accel_call = f"bsr 0x{cf.config.start + 0x55c:08x}"
    if (
        texts[0] != "sts.l pr,@-r15"
        or texts[-3:] != ["lds.l @r15+,pr", "rts", "nop"]
        or texts.count(ascd_call) != 1
        or texts.count(live_call) != 1
        or texts.count(accel_call) != 1
        or texts.count("bsr cf_commit_with_mil") != 1
        or texts.count("jsr @r0") != 1
    ):
        raise ValueError(
            f"{parsed.path}: cruise_free_menu call structure differs"
        )


def _validate_eeprom_persistence(parsed, layout):
    ee = layout.eeprom_persistence
    if ee is None:
        raise ValueError(
            f"{parsed.path}: eeprom_persistence unit requires [eeprom_persistence]"
        )
    instructions = [
        item for item in parsed.statements if item.kind == "instruction"
    ]
    texts = [item.text.lower() for item in instructions]
    allowed = {f"r{number}" for number in range(13)} | {"r15", "pr"}
    for statement in instructions:
        forbidden = set(REGISTER_RE.findall(statement.text.lower())) - allowed
        if forbidden:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: eeprom_persistence "
                f"uses protected registers: {', '.join(sorted(forbidden))}"
            )
    words = _word_literals(parsed)
    expected_words = {
        "ee_page_a_const": ee.page_a_address,
        "ee_page_b_const": ee.page_b_address,
        "ee_page_a_2": ee.page_a_address,
        "ee_page_b_2": ee.page_b_address,
        "ee_cs_clear_mask": (~ee.pcdr_cs_mask) & 0xFFFF,
    }
    if words != expected_words:
        raise ValueError(
            f"{parsed.path}: eeprom_persistence word literals differ: "
            f"actual={words} expected={expected_words}"
        )
    if (
        "eeprom_boot_restore" not in parsed.labels
        or "eeprom_warm_sync" not in parsed.labels
        or "eeprom_task_wrapper" not in parsed.labels
        or texts.count("jsr @r0") != 17
    ):
        raise ValueError(
            f"{parsed.path}: eeprom_persistence entry or JSR contract differs"
        )
    expected_immediates = {
        f"tst 0x{ee.pldr_ig_mask:x},r0",
        f"tst 0x{ee.ig_on_mask:x},r0",
        f"tst 0x{ee.start_mask:x},r0",
        f"tst 0x{ee.shutdown_req_mask:x},r0",
        f"or 0x{ee.pcdr_cs_mask:x},r0",
        (
            f"mov #-0x{(0x100 - ee.vbat_min_raw) & 0xFF:x},r3"
            if ee.vbat_min_raw >= 0x80
            else f"mov #0x{ee.vbat_min_raw:x},r3"
        ),
    }
    missing_immediates = expected_immediates - set(texts)
    if missing_immediates:
        raise ValueError(
            f"{parsed.path}: eeprom_persistence immediate operands disagree "
            f"with [eeprom_persistence]: {sorted(missing_immediates)}"
        )


def _validate_secondary_cvtc_adapter(parsed):
    _validate_registers_and_control_flow(parsed, 0)
    texts = _instruction_texts(parsed)
    required = {
        "mov #0x5,r1",
        "cmp/hs r1,r0",
        "mov #0x0,r0",
        "shll2 r0",
        "mov.l @(r0,r2),r4",
        "jmp @r3",
        "nop",
    }
    if not required <= set(texts):
        raise ValueError(
            f"{parsed.path}: second CVTC adapter contract differs"
        )
    if texts.count("jmp @r3") != 2:
        raise ValueError(
            f"{parsed.path}: second CVTC adapter tail count differs"
        )


def _validate_ignition_state_adapter(parsed):
    _validate_registers_and_control_flow(parsed, 0)
    texts = _instruction_texts(parsed)
    required = {
        "mov #0x5,r1",
        "cmp/hs r1,r0",
        "mov #0x0,r0",
        "shll2 r0",
        "mov.l @(r0,r2),r4",
        "jmp @r3",
        "nop",
    }
    if not required <= set(texts):
        raise ValueError(
            f"{parsed.path}: ignition state adapter contract differs"
        )
    if texts.count("cmp/eq r0,r4") != 4 or texts.count("jmp @r3") != 2:
        raise ValueError(
            f"{parsed.path}: ignition state adapter branch count differs"
        )
