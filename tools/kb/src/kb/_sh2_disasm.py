"""SH-2E mnemonics, disassembly, and register-preserving token shapes."""

from __future__ import annotations

MASK = 0xFFFFFFFF

_CTRL_REGS = {0x0: "sr", 0x1: "gbr", 0x2: "vbr"}
_SYS_REGS = {0x0: "mach", 0x1: "macl", 0x2: "pr", 0x5: "fpul", 0x6: "fpscr"}

_G0_EXACT = {
    0x0008: "clrt",
    0x0018: "sett",
    0x0028: "clrmac",
    0x0048: "clrs",
    0x0058: "sets",
    0x0068: "nott",
    0x0009: "nop",
    0x0019: "div0u",
    0x000B: "rts",
    0x001B: "sleep",
    0x002B: "rte",
    0x003B: "brk",
    0x005B: "resbank",
    0x006B: "rts/n",
}
_G0_LOW = {
    0x0: "movi20",
    0x1: "movi20s",
    0x4: "mov.b",
    0x5: "mov.w",
    0x6: "mov.l",
    0x7: "mul.l",
    0xC: "mov.b",
    0xD: "mov.w",
    0xE: "mov.l",
    0xF: "mac.l",
}
_G2_LOW = {
    0x0: "mov.b",
    0x1: "mov.w",
    0x2: "mov.l",
    0x4: "mov.b",
    0x5: "mov.w",
    0x6: "mov.l",
    0x7: "div0s",
    0x8: "tst",
    0x9: "and",
    0xA: "xor",
    0xB: "or",
    0xC: "cmp/str",
    0xD: "xtrct",
    0xE: "mulu.w",
    0xF: "muls.w",
}
_G3_LOW = {
    0x0: "cmp/eq",
    0x2: "cmp/hs",
    0x3: "cmp/ge",
    0x4: "div1",
    0x5: "dmulu.l",
    0x6: "cmp/hi",
    0x7: "cmp/gt",
    0x8: "sub",
    0xA: "subc",
    0xB: "subv",
    0xC: "add",
    0xD: "dmuls.l",
    0xE: "addc",
    0xF: "addv",
}
_G4_UNARY = {
    (0x0, 0x0): "shll",
    (0x0, 0x1): "dt",
    (0x0, 0x2): "shal",
    (0x1, 0x0): "shlr",
    (0x1, 0x1): "cmp/pz",
    (0x1, 0x2): "shar",
    (0x4, 0x0): "rotl",
    (0x4, 0x2): "rotcl",
    (0x5, 0x0): "rotr",
    (0x5, 0x1): "cmp/pl",
    (0x5, 0x2): "rotcr",
    (0x8, 0x0): "shll2",
    (0x8, 0x1): "shll8",
    (0x8, 0x2): "shll16",
    (0x9, 0x0): "shlr2",
    (0x9, 0x1): "shlr8",
    (0x9, 0x2): "shlr16",
}
_G6_LOW = (
    "mov.b",
    "mov.w",
    "mov.l",
    "mov",
    "mov.b",
    "mov.w",
    "mov.l",
    "not",
    "swap.b",
    "swap.w",
    "negc",
    "neg",
    "extu.b",
    "extu.w",
    "exts.b",
    "exts.w",
)
_G8_BRANCH = {0x9: "bt", 0xB: "bf", 0xD: "bt/s", 0xF: "bf/s"}
_GC_IMM = {0x8: "tst", 0x9: "and", 0xA: "xor", 0xB: "or"}
_GC_GBR_BIT = {0xC: "tst.b", 0xD: "and.b", 0xE: "xor.b", 0xF: "or.b"}
_GF_BIN = {0x0: "fadd", 0x1: "fsub", 0x2: "fmul", 0x3: "fdiv", 0x4: "fcmp/eq", 0x5: "fcmp/gt"}
_GF_UNARY_M = {
    0x0: "fsts",
    0x1: "flds",
    0x2: "float",
    0x3: "ftrc",
    0x4: "fneg",
    0x5: "fabs",
    0x6: "fsqrt",
    0x8: "fldi0",
    0x9: "fldi1",
}
_G0_LOW3_MN = {0x0: "bsrf", 0x2: "braf", 0x8: "pref"}
_G0_LOW9_MN = {0x2: "movt", 0x3: "movrt"}
_G4_LOW4_MN = {0x8: "divu", 0x9: "divs"}
_G4_LOWB_MN = {0x0: "jsr", 0x1: "tas.b", 0x2: "jmp", 0x4: "jsr/n"}
_TOP_SIMPLE_MN = {
    0x1: "mov.l",
    0x5: "mov.l",
    0x7: "add",
    0x9: "mov.w",
    0xA: "bra",
    0xB: "bsr",
    0xD: "mov.l",
    0xE: "mov",
}

SH2A_BIT_SUBOPS = frozenset((0x0, 0x1, 0x2, 0x3, 0x4, 0x5, 0x6, 0xB, 0xC, 0xD))


def _sext(value: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (value & (sign - 1)) - (value & sign)


def insn_length(word: int, next_word: int | None = None) -> int:
    """Byte length of a SuperH instruction from its leading 16-bit word
    and optional following 16-bit word (for SH-2A 32-bit encodings).

    SH-2E instructions are 2 bytes; Ghidra's SuperH SH-2A SLEIGH also decodes
    three 4-byte families:
    - `movi20` (`0x0xx0`) and `movi20s` (`0x0xx1`)
    - `0x3xx1` (`mov.{b,w,l}`, `movu.{b,w}`, `fmov.s` with 12-bit disp) when
      `(next_word >> 12) <= 0x9`
    - `0x3x{0..7}9` (`b*.b` with 12-bit disp) when
      `(next_word >> 12) in SH2A_BIT_SUBOPS`
    """
    if (word & 0xF00E) == 0x0000:
        return 4
    if next_word is not None:
        low = word & 0xF00F
        if low == 0x3001 and (next_word >> 12) <= 0x9:
            return 4
        if low == 0x3009 and (word & 0x0080) == 0 and (next_word >> 12) in SH2A_BIT_SUBOPS:
            return 4
    return 2


def reference_width(mn: str) -> int:
    """Byte width of a memory reference implied by an instruction mnemonic.

    Matches `ExportFunctionSignatures.java:referenceWidth`.
    """
    if mn.endswith(".b"):
        return 1
    if mn.endswith(".w"):
        return 2
    if mn.endswith(".l"):
        return 4
    return 0


def _mn_group0(word: int, m: int, low: int) -> str:  # noqa: PLR0911
    result = _G0_EXACT.get(word) or _G0_LOW.get(low)
    if result is not None:
        return result
    if low == 0x2 and m in _CTRL_REGS:
        return "stc"
    if low == 0x3:
        return _G0_LOW3_MN.get(m, "unknown")
    if low == 0x9:
        return _G0_LOW9_MN.get(m, "unknown")
    if low == 0xA:
        if m in _SYS_REGS:
            return "sts"
        return "stc" if m == 0x4 else "unknown"
    return "rtv/n" if (low == 0xB and m == 0x7) else "unknown"


def _mn_group4(m: int, low: int) -> str:  # noqa: PLR0911
    unary = _G4_UNARY.get((low, m))
    if unary is not None:
        return unary
    if low in (0x2, 0x6) and m in _SYS_REGS:
        return "sts.l" if low == 0x2 else "lds.l"
    if low in (0x3, 0x7) and m in _CTRL_REGS:
        return "stc.l" if low == 0x3 else "ldc.l"
    if low == 0x4:
        return _G4_LOW4_MN.get(m, "unknown")
    if low == 0xA:
        if m in _SYS_REGS:
            return "lds"
        return "ldc" if m == 0x4 else "unknown"
    if low == 0xB:
        return _G4_LOWB_MN.get(m, "unknown")
    if low == 0xE and m in _CTRL_REGS:
        return "ldc"
    return {0xC: "shad", 0xD: "shld", 0xF: "mac.w"}.get(low, "unknown")


def _mn_group8(n: int, low: int) -> str:
    if n in (0x0, 0x4):
        return "mov.b"
    if n in (0x1, 0x5):
        return "mov.w"
    if n == 0x6:
        return "bclr" if low < 8 else "bset"
    if n == 0x7:
        return "bst" if low < 8 else "bld"
    if n == 0x8:
        return "cmp/eq"
    return _G8_BRANCH.get(n, "unknown")


def _mn_group12(n: int) -> str:  # noqa: PLR0911
    if n in (0x0, 0x4):
        return "mov.b"
    if n in (0x1, 0x5):
        return "mov.w"
    if n in (0x2, 0x6):
        return "mov.l"
    if n == 0x3:
        return "trapa"
    if n == 0x7:
        return "mova"
    if n in _GC_IMM:
        return _GC_IMM[n]
    return _GC_GBR_BIT[n]


def _mn_group15(m: int, low: int) -> str:
    if low in _GF_BIN:
        return _GF_BIN[low]
    if 0x6 <= low <= 0xB:
        return "fmov.s"
    if low == 0xC:
        return "fmov"
    if low == 0xD:
        return _GF_UNARY_M.get(m, "unknown")
    return "fmac" if low == 0xE else "unknown"


def mnemonic(word: int) -> str:  # noqa: PLR0911
    """Lowercase Ghidra SuperH SLEIGH base mnemonic for a 16-bit instruction word.

    Returns `"unknown"` for unrecognized encodings. Delay-slot `_` prefixes are
    context-dependent and not part of the single-word mnemonic.
    """
    word &= 0xFFFF
    top = word >> 12
    simple = _TOP_SIMPLE_MN.get(top)
    if simple is not None:
        return simple
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    if top == 0x0:
        return _mn_group0(word, m, low)
    if top == 0x2:
        return _G2_LOW.get(low, "unknown")
    if top == 0x3:
        return _G3_LOW.get(low, "unknown")
    if top == 0x4:
        return _mn_group4(m, low)
    if top == 0x6:
        return _G6_LOW[low]
    if top == 0x8:
        return _mn_group8(n, low)
    if top == 0xC:
        return _mn_group12(n)
    return _mn_group15(m, low)


def _fmt_hex(value: int, *, signed: bool = False) -> str:
    if signed and value < 0:
        return f"-0x{-value:x}"
    return f"0x{value:x}"


def _fmt_movi20(low: int, m: int, rn: str, *, normalized: bool, next_word: int | None) -> str:
    mn = "movi20" if low == 0x0 else "movi20s"
    if normalized:
        return f"{mn} #,{rn}"
    if next_word is not None:
        imm20 = _sext((m << 16) | (next_word & 0xFFFF), 20)
        if low == 0x1:
            imm20 <<= 8
        return f"{mn} #{_fmt_hex(imm20, signed=True)},{rn}"
    return f"{mn} #{_fmt_hex(m)},{rn}"


def _fmt_group0(  # noqa: C901, PLR0911, PLR0912, PLR0913
    word: int,
    m: int,
    low: int,
    rn: str,
    rm: str,
    *,
    normalized: bool,
    next_word: int | None,
) -> str | None:
    exact = _G0_EXACT.get(word)
    if exact is not None:
        return exact
    if low in (0x0, 0x1):
        return _fmt_movi20(low, m, rn, normalized=normalized, next_word=next_word)
    if low == 0x2 and m in _CTRL_REGS:
        return f"stc {_CTRL_REGS[m]},{rn}"
    if low == 0x3 and m in _G0_LOW3_MN:
        return f"pref @{rn}" if m == 0x8 else f"{_G0_LOW3_MN[m]} {rn}"
    if low in (0x4, 0x5, 0x6):
        return f"{_G0_LOW[low]} {rm},@(r0,{rn})"
    if low == 0x7:
        return f"mul.l {rm},{rn}"
    if low == 0x9 and m in _G0_LOW9_MN:
        return f"{_G0_LOW9_MN[m]} {rn}"
    if low == 0xA:
        if m in _SYS_REGS:
            return f"sts {_SYS_REGS[m]},{rn}"
        if m == 0x4:
            return f"stc tbr,{rn}"
    if low == 0xB and m == 0x7:
        return f"rtv/n {rn}"
    if low in (0xC, 0xD, 0xE):
        return f"{_G0_LOW[low]} @(r0,{rm}),{rn}"
    if low == 0xF:
        return f"mac.l @{rm}+,@{rn}+"
    return None


def _fmt_group4(m: int, low: int, rn: str, rm: str) -> str | None:  # noqa: C901, PLR0911, PLR0912
    unary = _G4_UNARY.get((low, m))
    if unary is not None:
        return f"{unary} {rn}"
    if low == 0x2 and m in _SYS_REGS:
        return f"sts.l {_SYS_REGS[m]},@-{rn}"
    if low == 0x3 and m in _CTRL_REGS:
        return f"stc.l {_CTRL_REGS[m]},@-{rn}"
    if low == 0x4 and m in _G4_LOW4_MN:
        return f"{_G4_LOW4_MN[m]} r0,{rn}"
    if low == 0x6 and m in _SYS_REGS:
        return f"lds.l @{rn}+,{_SYS_REGS[m]}"
    if low == 0x7 and m in _CTRL_REGS:
        return f"ldc.l @{rn}+,{_CTRL_REGS[m]}"
    if low == 0xA:
        if m in _SYS_REGS:
            return f"lds {rn},{_SYS_REGS[m]}"
        if m == 0x4:
            return f"ldc {rn},tbr"
    if low == 0xB and m in _G4_LOWB_MN:
        return f"{_G4_LOWB_MN[m]} @{rn}"
    if low in (0xC, 0xD):
        return f"{'shad' if low == 0xC else 'shld'} {rm},{rn}"
    if low == 0xE and m in _CTRL_REGS:
        return f"ldc {rn},{_CTRL_REGS[m]}"
    if low == 0xF:
        return f"mac.w @{rm}+,@{rn}+"
    return None


def _fmt_group8(  # noqa: PLR0911, PLR0913
    word: int,
    pc: int,
    n: int,
    low: int,
    rm: str,
    *,
    normalized: bool,
) -> str | None:
    if n in (0x0, 0x1):
        disp = "#" if normalized else _fmt_hex(low * (1 << n))
        return f"{'mov.b' if n == 0 else 'mov.w'} r0,@({disp},{rm})"
    if n in (0x4, 0x5):
        disp = "#" if normalized else _fmt_hex(low * (1 << (n - 0x4)))
        return f"{'mov.b' if n == 4 else 'mov.w'} @({disp},{rm}),r0"
    if n == 0x6:
        mn = "bclr" if low < 8 else "bset"
        imm = "#" if normalized else f"#{low & 7}"
        return f"{mn} {imm},{rm}"
    if n == 0x7:
        mn = "bst" if low < 8 else "bld"
        imm = "#" if normalized else f"#{low & 7}"
        return f"{mn} {imm},{rm}"
    if n == 0x8:
        imm = "#" if normalized else f"#{_fmt_hex(_sext(word & 0xFF, 8), signed=True)}"
        return f"cmp/eq {imm},r0"
    br = _G8_BRANCH.get(n)
    if br is not None:
        if normalized:
            return f"{br} #"
        target = (pc + 4 + _sext(word & 0xFF, 8) * 2) & MASK
        return f"{br} 0x{target:08x}"
    return None


def _fmt_group12(word: int, pc: int, n: int, *, normalized: bool) -> str | None:  # noqa: PLR0911
    disp_byte = word & 0xFF
    if n in (0x0, 0x1, 0x2):
        mn = ("mov.b", "mov.w", "mov.l")[n]
        disp = "#" if normalized else _fmt_hex(disp_byte * (1 << n))
        return f"{mn} r0,@({disp},gbr)"
    if n == 0x3:
        imm = "#" if normalized else f"#{_fmt_hex(disp_byte)}"
        return f"trapa {imm}"
    if n in (0x4, 0x5, 0x6):
        mn = ("mov.b", "mov.w", "mov.l")[n - 0x4]
        disp = "#" if normalized else _fmt_hex(disp_byte * (1 << (n - 0x4)))
        return f"{mn} @({disp},gbr),r0"
    if n == 0x7:
        if normalized:
            return "mova @(#,pc),r0"
        target = ((pc & ~3) + 4 + disp_byte * 4) & MASK
        return f"mova @(0x{target:08x}),r0"
    if n in _GC_IMM:
        imm = "#" if normalized else f"#{_fmt_hex(disp_byte)}"
        return f"{_GC_IMM[n]} {imm},r0"
    if n in _GC_GBR_BIT:
        imm = "#" if normalized else f"#{_fmt_hex(disp_byte)}"
        return f"{_GC_GBR_BIT[n]} {imm},@(r0,gbr)"
    return None


def _fmt_group15(n: int, m: int, low: int, rn: str, rm: str) -> str | None:  # noqa: PLR0911
    frn = f"fr{n}"
    frm = f"fr{m}"
    if low in _GF_BIN:
        return f"{_GF_BIN[low]} {frm},{frn}"
    if low in (0x6, 0x7, 0x8, 0x9, 0xA, 0xB):
        templates = {
            0x6: f"fmov.s @(r0,{rm}),{frn}",
            0x7: f"fmov.s {frm},@(r0,{rn})",
            0x8: f"fmov.s @{rm},{frn}",
            0x9: f"fmov.s @{rm}+,{frn}",
            0xA: f"fmov.s {frm},@{rn}",
            0xB: f"fmov.s {frm},@-{rn}",
        }
        return templates[low]
    if low == 0xC:
        return f"fmov {frm},{frn}"
    if low == 0xD:
        fpul_forms = {
            0x0: f"fsts fpul,{frn}",
            0x1: f"flds {frn},fpul",
            0x2: f"float fpul,{frn}",
            0x3: f"ftrc {frn},fpul",
        }
        if m in fpul_forms:
            return fpul_forms[m]
        if m in _GF_UNARY_M:
            return f"{_GF_UNARY_M[m]} {frn}"
    if low == 0xE:
        return f"fmac fr0,{frm},{frn}"
    return None


def _fmt_simple_top(  # noqa: C901, PLR0911, PLR0912, PLR0913, PLR0917
    top: int,
    word: int,
    pc: int,
    low: int,
    rn: str,
    rm: str,
    *,
    normalized: bool,
) -> str | None:
    if top == 0x1:
        disp = "#" if normalized else _fmt_hex(low * 4)
        return f"mov.l {rm},@({disp},{rn})"
    if top == 0x2:
        mn = _G2_LOW.get(low)
        if mn is None:
            return None
        if low in (0x0, 0x1, 0x2):
            return f"{mn} {rm},@{rn}"
        if low in (0x4, 0x5, 0x6):
            return f"{mn} {rm},@-{rn}"
        return f"{mn} {rm},{rn}"
    if top == 0x3:
        mn = _G3_LOW.get(low)
        return f"{mn} {rm},{rn}" if mn is not None else None
    if top == 0x5:
        disp = "#" if normalized else _fmt_hex(low * 4)
        return f"mov.l @({disp},{rm}),{rn}"
    if top == 0x6:
        mn = _G6_LOW[low]
        if low in (0x0, 0x1, 0x2):
            return f"{mn} @{rm},{rn}"
        if low in (0x4, 0x5, 0x6):
            return f"{mn} @{rm}+,{rn}"
        return f"{mn} {rm},{rn}"
    if top == 0x7:
        imm = "#" if normalized else f"#{_fmt_hex(_sext(word & 0xFF, 8), signed=True)}"
        return f"add {imm},{rn}"
    if top == 0x9:
        if normalized:
            return f"mov.w @(#,pc),{rn}"
        target = (pc + 4 + (word & 0xFF) * 2) & MASK
        return f"mov.w @(0x{target:08x}),{rn}"
    if top in (0xA, 0xB):
        mn = "bra" if top == 0xA else "bsr"
        if normalized:
            return f"{mn} #"
        target = (pc + 4 + _sext(word & 0xFFF, 12) * 2) & MASK
        return f"{mn} 0x{target:08x}"
    if top == 0xD:
        if normalized:
            return f"mov.l @(#,pc),{rn}"
        target = ((pc & ~3) + 4 + (word & 0xFF) * 4) & MASK
        return f"mov.l @(0x{target:08x}),{rn}"
    if top == 0xE:
        imm = "#" if normalized else f"#{_fmt_hex(_sext(word & 0xFF, 8), signed=True)}"
        return f"mov {imm},{rn}"
    return None


def _format_insn(word: int, pc: int, *, normalized: bool, next_word: int | None = None) -> str:
    word &= 0xFFFF
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    rn = f"r{n}"
    rm = f"r{m}"
    if top == 0x0:
        rendered = _fmt_group0(word, m, low, rn, rm, normalized=normalized, next_word=next_word)
    elif top == 0x4:
        rendered = _fmt_group4(m, low, rn, rm)
    elif top == 0x8:
        rendered = _fmt_group8(word, pc, n, low, rm, normalized=normalized)
    elif top == 0xC:
        rendered = _fmt_group12(word, pc, n, normalized=normalized)
    elif top == 0xF:
        rendered = _fmt_group15(n, m, low, rn, rm)
    else:
        rendered = _fmt_simple_top(top, word, pc, low, rn, rm, normalized=normalized)
    if rendered is not None:
        return rendered
    return "unknown" if normalized else f".word 0x{word:04x}"


def disasm(word: int, pc: int = 0, next_word: int | None = None) -> str:
    """Readable SH-2E disassembly for one instruction word at `pc`.

    When `next_word` is supplied for 32-bit `movi20`/`movi20s`, renders the full
    signed 20-bit immediate (shifted left 8 bits for `movi20s`).
    """
    return _format_insn(word, pc, normalized=False, next_word=next_word)


def token_shape(word: int) -> str:
    """Register-preserving normalized SH-2E token shape for structural matching.

    Preserves `r0..r15`, `fr0..fr15`, and control/system registers while
    collapsing immediates, displacements, and PC-relative targets to `#`,
    independently of Ghidra's symbol table.
    """
    return _format_insn(word, 0, normalized=True)
