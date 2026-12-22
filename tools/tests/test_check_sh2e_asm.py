"""Unit tests for the offline SH-2E static assembly linter (`tools/check_sh2e_asm.py`)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from tools import check_sh2e_asm

if TYPE_CHECKING:
    import pytest


def _codes(rel: str, text: str) -> list[tuple[int, str]]:
    diags = check_sh2e_asm.lint_source(Path(rel), text.encode("utf-8"))
    return [(d.line, d.code) for d in diags]


def test_delay_slot_forbids_pc_relative_including_numeric_and_offset_targets() -> None:
    asm = (
        ".text\n"
        ".balign 4\n"
        "entry:\n"
        "    bra .Ldone\n"
        "    mov.l @(.Llit,pc),r0\n"
        "    bsr .Ldone\n"
        "    mov.w .Lwlit,r1\n"
        "    bt/s .Ldone\n"
        "    rts\n"
        "    jsr @r0\n"
        "    bt .Ldone\n"
        "    rte\n"
        "    mova @(.Llit,pc),r0\n"
        "    bra .Ldone\n"
        "    mov.l 1f,r0\n"
        "    bra .Ldone\n"
        "    mov.l .Llit+4,r0\n"
        "    bra .Ldone; mov.l .Llit,r2\n"
        "    bra .Ldone; mov.l .Llit,sp\n"
        "    bra .Ldone; nop\n"
        ".Ldone:\n"
        "    rts\n"
        "    nop\n"
        "    .balign 4\n"
        "1:\n"
        ".Llit:\n"
        "    .long 0x12345678\n"
        ".Lwlit:\n"
        "    .word 0x1234\n"
    )
    assert _codes("tools/example.s", asm) == [
        (5, "delay-slot-pc-relative"),
        (7, "delay-slot-pc-relative"),
        (9, "delay-slot-branch"),
        (11, "delay-slot-branch"),
        (13, "delay-slot-pc-relative"),
        (15, "delay-slot-pc-relative"),
        (17, "delay-slot-pc-relative"),
        (18, "delay-slot-pc-relative"),
        (19, "delay-slot-pc-relative"),
    ]


def test_delay_slot_allows_safe_instructions_labels_and_conditional_branches() -> None:
    asm = (
        ".text\n"
        ".balign 4\n"
        "entry:\n"
        "    bra .Ldone\n"
        "slot_label:\n"
        "    mov.l @r15+,r0\n"
        ".Ldone:\n"
        "    bt/s .Lout\n"
        "    add #1,r4\n"
        "#if MODE == 1\n"
        "    bt/s .Lout\n"
        "#else\n"
        "    bf/s .Lout\n"
        "#endif\n"
        "    mov.l r0,@r1\n"
        ".Lout:\n"
        "    rts\n"
        "    nop\n"
    )
    assert _codes("tools/example.S", asm) == []


def test_delay_slot_propagates_unclosed_branch_out_of_conditional() -> None:
    asm = (
        ".text\n"
        "#if MODE == 1\n"
        "    bra .Lout\n"
        "#else\n"
        "    nop\n"
        "#endif\n"
        "    mov.l .Llit,r0\n"
        ".Lout:\n"
        "    rts\n"
        "    nop\n"
        "    .balign 4\n"
        ".Llit:\n"
        "    .long 0x12345678\n"
    )
    assert _codes("tools/cond_slot.S", asm) == [(7, "delay-slot-pc-relative")]

    # Mutually exclusive conditionals must not collide on delay slots, nor clear each other.
    disjoint_ok = (
        ".text\n"
        "#  if MODE == 1\n"
        "    bt/s .Lout\n"
        "#  endif\n"
        "#  if MODE == 2\n"
        "    bf/s .Lout\n"
        "#  endif\n"
        "    add #1,r0\n"
        ".Lout:\n"
        "    rts\n"
        "    nop\n"
    )
    assert _codes("tools/disjoint_ok.S", disjoint_ok) == []

    disjoint_missing = (
        ".text\n"
        "#if MODE == 1\n"
        "    bra .Lout\n"
        "#endif\n"
        "#if MODE == 2\n"
        "    nop\n"
        "#endif\n"
        ".Lout:\n"
        "    rts\n"
        "    nop\n"
    )
    assert _codes("tools/disjoint_missing.S", disjoint_missing) == [(9, "delay-slot-branch")]


def test_delay_slot_missing_and_inline_suppression_across_all_rules() -> None:
    asm = ".text\nentry:\n    rts\n    .balign 4\n    .long 0x11223344\n"
    assert _codes("tools/example.s", asm) == [(4, "delay-slot-missing")]

    rept_missing = ".text\n    .rept 2\n    bra .Lout\n    .endr\n.Lout:\n    nop\n"
    assert _codes("tools/rept.s", rept_missing) == [(4, "delay-slot-missing")]

    suppressed = (
        ".text\n"
        "entry:\n"
        "    bra .Lout\n"
        "    .word 0xD304 /* sh2e-lint: disable=delay-slot-missing */\n"
        ".Lout:\n"
        "    rts\n"
        "    nop\n"
        ".Lunused: /* sh2e-lint: disable=unused-local-label */\n"
        "    nop\n"
        ".Lback:\n"
        "    .balign 4\n"
        "    .long 0x12345678\n"
        "    mov.l .Lback,r0 ! sh2e-lint: disable=pc-relative-backward\n"
    )
    assert _codes("tools/probe.S", suppressed) == []


def test_pool_alignment_checks_including_after_conditional() -> None:
    unaligned_long = ".org 0x1000\nentry:\n    rts\n    nop\n    nop\nlit:\n    .long 0x12345678\n"
    assert _codes("patches/example.s", unaligned_long) == [(7, "unaligned-long-pool")]

    missing_align = ".org 0x1000\nentry:\n    rts\n    nop\nlit:\n    .long 0x12345678\n"
    assert _codes("patches/example.s", missing_align) == [(6, "missing-pool-alignment")]

    missing_after_if = (
        ".org 0x1000\n.if OPT\n    nop\n.endif\n    rts\n    nop\nlit:\n    .long 0x12345678\n"
    )
    assert _codes("patches/cond_pool.s", missing_after_if) == [(8, "missing-pool-alignment")]

    unaligned_word = ".text\n    .byte 0x01\n    .word 0x1234\n"
    assert _codes("tools/example.s", unaligned_word) == [(3, "unaligned-word-pool")]

    aligned_ok = (
        ".org 0x1000\n"
        "entry:\n"
        "    mov.l @(lit,pc),r0\n"
        "    rts\n"
        "    nop\n"
        ".align 4\n"
        "lit:\n"
        "    .long 0x12345678\n"
    )
    assert _codes("patches/example.s", aligned_ok) == []


def test_pc_relative_displacement_range_alignment_direction_and_sections() -> None:
    nops_510 = "    nop\n" * 255
    nops_512 = "    nop\n" * 256
    nops_1020 = "    nop\n" * 510

    word_ok = f".text\n.balign 4\n    mov.w .Lw,r0\n    nop\n{nops_510}.Lw:\n    .word 0x1234\n"
    assert _codes("tools/ok_w.s", word_ok) == []

    word_far = f".text\n.balign 4\n    mov.w .Lw,r0\n    nop\n{nops_512}.Lw:\n    .word 0x1234\n"
    assert _codes("tools/far_w.s", word_far) == [(3, "pc-relative-out-of-range")]

    long_far = (
        ".org 0x1000\n"
        "    mov.l @(far_lit,pc),r0\n"
        "    nop\n"
        f"{nops_1020}"
        "    nop\n"
        "    nop\n"
        ".align 4\n"
        "far_lit:\n"
        "    .long 0x12345678\n"
    )
    assert _codes("patches/far_l.s", long_far) == [(2, "pc-relative-out-of-range")]

    misaligned = ".org 0x1000\n    mov.l @(bad,pc),r0\n    nop\n    nop\nbad:\n    .word 0x1234\n"
    assert _codes("patches/misaligned.s", misaligned) == [(2, "pc-relative-misaligned")]

    backward = ".org 0x1000\nprev_lit:\n    .long 0x12345678\n    mov.l @(prev_lit,pc),r0\n"
    assert _codes("patches/back.s", backward) == [(4, "pc-relative-backward")]

    # Numeric .org in distinct sections must not collide across section boundaries.
    two_sections = (
        ".section .a\n"
        ".org 0x10\n"
        "    mov.l .Ltarget,r0\n"
        ".section .b\n"
        ".org 0x04\n"
        ".Ltarget:\n"
        "    .long 0x12345678\n"
    )
    assert _codes("tools/sections.s", two_sections) == []


def test_duplicate_and_unused_local_labels_and_string_comments() -> None:
    dup_and_unused = (
        ".text\n"
        "foo:\n"
        "    nop\n"
        "foo:\n"
        "    nop\n"
        ".L_unused:\n"
        "    nop\n"
        ".L_used_in_space:\n"
        "    .space .L_used_in_space - foo\n"
        '    .asciz "keep ! ; // inside string"\n'
        "1:\n"
        "    nop\n"
        "1:\n"
        "    rts\n"
        "    nop\n"
    )
    assert _codes("tools/labels.s", dup_and_unused) == [
        (4, "duplicate-label"),
        (6, "unused-local-label"),
    ]

    conditional_ok = (
        ".text\n"
        "#if MODE == 1\n"
        "handler:\n"
        "    nop\n"
        "#elif MODE == 2\n"
        "handler:\n"
        "    nop\n"
        "#endif\n"
        "#if MODE == 34\n"
        "alt:\n"
        "    nop\n"
        "#endif\n"
        "#if MODE != 34\n"
        "alt:\n"
        "    nop\n"
        "#endif\n"
        "#define ALIAS .Ldefined_target\n"
        "lbl: .if FLAG\n"
        ".Ldefined_target:\n"
        "    nop\n"
        ".endif\n"
    )
    assert _codes("tools/cond.S", conditional_ok) == []


def test_formatting_hygiene_checks() -> None:
    bad = b"    nop   \r\n\t nop\n    rts\n    nop"
    diags = check_sh2e_asm.lint_source(Path("tools/bad.s"), bad)
    assert [(d.line, d.code) for d in diags] == [
        (1, "crlf"),
        (1, "trailing-whitespace"),
        (2, "mixed-indentation"),
        (4, "missing-final-newline"),
    ]


def test_discovery_and_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / "good.s"
    good.write_text(".text\n    rts\n    nop\n", encoding="utf-8")
    bad = tmp_path / "bad.S"
    bad.write_text(".text\n    bra .Ldone\n    rts\n.Ldone:\n    nop\n", encoding="utf-8")
    ignored = tmp_path / "ignored.s"
    ignored.write_text("    nop   \n", encoding="utf-8")

    assert check_sh2e_asm.main(["--root", str(tmp_path), "good.s"]) == 0
    assert check_sh2e_asm.main(["--root", str(tmp_path), "bad.S"]) == 1
    captured = capsys.readouterr()
    assert "bad.S:3: [delay-slot-branch]" in captured.err

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("ignored.s\nbad.S\n", encoding="utf-8")
    assert check_sh2e_asm.discover_asm_files(tmp_path) == [Path("good.s")]
    assert check_sh2e_asm.main(["--root", str(tmp_path)]) == 0
