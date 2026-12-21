"""SH-2E instruction decoding for the L0 derivations.

Compact L0 stores only function byte ranges (`function_ranges.csv`), so the
derivations, mnemonics, reference widths, and normalized instruction shapes
decode the instruction word of the stock image at each instruction address.
"""

from dataclasses import dataclass

MASK = 0xFFFFFFFF
CALLER_SAVED = frozenset(range(8))


@dataclass(frozen=True)
class Access:
    """A memory operand: `base` is a register number or "gbr", `disp` a byte
    offset, `size` the width in bytes, and `mode` load, store, or update.
    `indexed` adds R0 to the base."""

    base: object
    disp: int
    size: int
    mode: str
    indexed: bool = False


@dataclass(frozen=True)
class Insn:
    """What one instruction word does to registers, memory, and control flow.

    `writes` lists the general registers the instruction sets. `value`
    states how `dest` gets its value when propagation can follow it:
    ("const", v), ("pool", address, size), ("mova", address), ("copy", m),
    ("addi", imm), ("add", m), ("sub", m), ("gbr",), ("extu", bits, m),
    ("exts", bits, m), or a shift of `dest` by `bits`: ("shl", bits),
    ("shr", bits), or ("sar", bits). `flow` is branch, cbranch, call, jump,
    or return; `target` is set when the word encodes it, and `delayed` marks
    a transfer with a delay slot. `gbr` is ("copy", m) for `ldc Rm,GBR` and
    ("unknown",) for any other GBR load.
    """

    word: int
    writes: frozenset = frozenset()
    dest: int | None = None
    value: tuple | None = None
    access: Access | None = None
    flow: str | None = None
    target: int | None = None
    delayed: bool = False
    gbr: tuple | None = None


def sext(value, bits):
    sign = 1 << (bits - 1)
    return (value & (sign - 1)) - (value & sign)


def _set(n, value=None):
    return {"writes": frozenset({n}), "dest": n, "value": value}


def _group0(word, n, m, low):
    if word == 0x000B or word == 0x002B:
        return Insn(word, flow="return", delayed=True)
    if low == 0x3 and m in (0x0, 0x2):
        return Insn(word, flow="call" if m == 0 else "jump", delayed=True)
    if low in (0x4, 0x5, 0x6):
        return Insn(word, access=Access(n, 0, 1 << (low - 0x4), "store", True))
    if low in (0xC, 0xD, 0xE):
        return Insn(word, access=Access(m, 0, 1 << (low - 0xC), "load", True), **_set(n))
    if low == 0xF:
        return Insn(word, writes=frozenset({n, m}), access=Access(m, 0, 4, "load"))
    if low == 0x2 and m == 0x1:
        return Insn(word, **_set(n, ("gbr",)))
    if low == 0x2 and m in (0x0, 0x2):
        return Insn(word, **_set(n))
    if low == 0xA and m in (0x0, 0x1, 0x2, 0x5, 0x6):
        return Insn(word, **_set(n))
    if low == 0x9 and m == 0x2:
        return Insn(word, **_set(n))
    return Insn(word)


def _group2(word, n, m, low):
    if low in (0x0, 0x1, 0x2):
        return Insn(word, access=Access(n, 0, 1 << low, "store"))
    if low in (0x4, 0x5, 0x6):
        size = 1 << (low - 0x4)
        return Insn(
            word,
            writes=frozenset({n}),
            dest=n,
            value=("addi", -size),
            access=Access(n, -size, size, "store"),
        )
    if low in (0x9, 0xA, 0xB, 0xD):
        return Insn(word, **_set(n))
    return Insn(word)


def _group3(word, n, m, low):
    if low == 0xC:
        return Insn(word, **_set(n, ("add", m)))
    if low == 0x8:
        return Insn(word, **_set(n, ("sub", m)))
    if low in (0x4, 0xA, 0xB, 0xE, 0xF):
        return Insn(word, **_set(n))
    return Insn(word)


# Register-only forms of group 4: low nibble and m field.
_G4_SET = {
    (0x0, 0x0),
    (0x1, 0x0),
    (0x4, 0x0),
    (0x5, 0x0),
    (0x8, 0x0),
    (0x9, 0x0),
    (0x0, 0x1),
    (0x8, 0x1),
    (0x9, 0x1),
    (0x0, 0x2),
    (0x1, 0x2),
    (0x4, 0x2),
    (0x5, 0x2),
    (0x8, 0x2),
    (0x9, 0x2),
}
# The shifts among them: shll, shal, shll2, shll8, shll16, shlr, shlr2,
# shlr8, shlr16, and shar.
_G4_SHIFTS = {
    (0x0, 0x0): ("shl", 1),
    (0x0, 0x2): ("shl", 1),
    (0x8, 0x0): ("shl", 2),
    (0x8, 0x1): ("shl", 8),
    (0x8, 0x2): ("shl", 16),
    (0x1, 0x0): ("shr", 1),
    (0x9, 0x0): ("shr", 2),
    (0x9, 0x1): ("shr", 8),
    (0x9, 0x2): ("shr", 16),
    (0x1, 0x2): ("sar", 1),
}


def _group4(word, n, m, low):
    if low == 0xB:
        if m == 0x0:
            return Insn(word, flow="call", delayed=True)
        if m == 0x2:
            return Insn(word, flow="jump", delayed=True)
        if m == 0x1:
            return Insn(word, access=Access(n, 0, 1, "update"))
        return Insn(word)
    if low == 0xE and m == 0x1:
        return Insn(word, gbr=("copy", n))
    if low in (0x2, 0x3):
        return Insn(
            word,
            writes=frozenset({n}),
            dest=n,
            value=("addi", -4),
            access=Access(n, -4, 4, "store"),
        )
    if low in (0x6, 0x7):
        return Insn(
            word,
            writes=frozenset({n}),
            dest=n,
            value=("addi", 4),
            access=Access(n, 0, 4, "load"),
            gbr=("unknown",) if (low, m) == (0x7, 0x1) else None,
        )
    if low == 0xF:
        return Insn(word, writes=frozenset({n, m}), access=Access(m, 0, 2, "load"))
    if (low, m) in _G4_SET:
        return Insn(word, **_set(n, _G4_SHIFTS.get((low, m))))
    return Insn(word)


def _group6(word, n, m, low):
    if low in (0x0, 0x1, 0x2):
        return Insn(word, access=Access(m, 0, 1 << low, "load"), **_set(n))
    if low == 0x3:
        return Insn(word, **_set(n, ("copy", m)))
    if low in (0x4, 0x5, 0x6):
        size = 1 << (low - 0x4)
        return Insn(word, writes=frozenset({n, m}), dest=n, access=Access(m, 0, size, "load"))
    if low in (0xC, 0xD):
        return Insn(word, **_set(n, ("extu", 8 if low == 0xC else 16, m)))
    if low in (0xE, 0xF):
        return Insn(word, **_set(n, ("exts", 8 if low == 0xE else 16, m)))
    return Insn(word, **_set(n))


def _group8(word, pc, n, m, low):
    if n in (0x0, 0x1):
        size = 1 << n
        return Insn(word, access=Access(m, low * size, size, "store"))
    if n in (0x4, 0x5):
        size = 1 << (n - 0x4)
        return Insn(word, access=Access(m, low * size, size, "load"), **_set(0))
    if n in (0x9, 0xB, 0xD, 0xF):
        return Insn(
            word,
            flow="cbranch",
            target=(pc + 4 + sext(word & 0xFF, 8) * 2) & MASK,
            delayed=n in (0xD, 0xF),
        )
    return Insn(word)


def _group12(word, pc, n):
    disp = word & 0xFF
    if n in (0x0, 0x1, 0x2):
        size = 1 << n
        return Insn(word, access=Access("gbr", disp * size, size, "store"))
    if n in (0x4, 0x5, 0x6):
        size = 1 << (n - 0x4)
        return Insn(word, access=Access("gbr", disp * size, size, "load"), **_set(0))
    if n == 0x7:
        return Insn(word, **_set(0, ("mova", ((pc & ~3) + 4 + disp * 4) & MASK)))
    if n in (0x9, 0xA, 0xB):
        return Insn(word, **_set(0))
    if n == 0xC:
        return Insn(word, access=Access("gbr", 0, 1, "load", True))
    if n in (0xD, 0xE, 0xF):
        return Insn(word, access=Access("gbr", 0, 1, "update", True))
    return Insn(word)


def _group15(word, n, m, low):
    if low == 0x6:
        return Insn(word, access=Access(m, 0, 4, "load", True))
    if low == 0x7:
        return Insn(word, access=Access(n, 0, 4, "store", True))
    if low == 0x8:
        return Insn(word, access=Access(m, 0, 4, "load"))
    if low == 0x9:
        return Insn(
            word, writes=frozenset({m}), dest=m, value=("addi", 4), access=Access(m, 0, 4, "load")
        )
    if low == 0xA:
        return Insn(word, access=Access(n, 0, 4, "store"))
    if low == 0xB:
        return Insn(
            word,
            writes=frozenset({n}),
            dest=n,
            value=("addi", -4),
            access=Access(n, -4, 4, "store"),
        )
    return Insn(word)


def decode(word, pc):
    """Decode the 16-bit instruction word at address `pc`."""
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    if top == 0x0:
        return _group0(word, n, m, low)
    if top == 0x1:
        return Insn(word, access=Access(n, low * 4, 4, "store"))
    if top == 0x2:
        return _group2(word, n, m, low)
    if top == 0x3:
        return _group3(word, n, m, low)
    if top == 0x4:
        return _group4(word, n, m, low)
    if top == 0x5:
        return Insn(word, access=Access(m, low * 4, 4, "load"), **_set(n))
    if top == 0x6:
        return _group6(word, n, m, low)
    if top == 0x7:
        return Insn(word, **_set(n, ("addi", sext(word & 0xFF, 8))))
    if top == 0x8:
        return _group8(word, pc, n, m, low)
    if top == 0x9:
        return Insn(word, **_set(n, ("pool", (pc + 4 + (word & 0xFF) * 2) & MASK, 2)))
    if top in (0xA, 0xB):
        return Insn(
            word,
            flow="branch" if top == 0xA else "call",
            target=(pc + 4 + sext(word & 0xFFF, 12) * 2) & MASK,
            delayed=True,
        )
    if top == 0xC:
        return _group12(word, pc, n)
    if top == 0xD:
        return Insn(word, **_set(n, ("pool", ((pc & ~3) + 4 + (word & 0xFF) * 4) & MASK, 4)))
    if top == 0xE:
        return Insn(word, **_set(n, ("const", sext(word & 0xFF, 8) & MASK)))
    return _group15(word, n, m, low)


# Mnemonic, disassembly, and register-preserving token shape -------------------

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


SH2A_BIT_SUBOPS = frozenset((0x0, 0x1, 0x2, 0x3, 0x4, 0x5, 0x6, 0xB, 0xC, 0xD))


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


def mnemonic(word: int) -> str:
    """Lowercase Ghidra SuperH SLEIGH base mnemonic for a 16-bit instruction word.

    Returns `"unknown"` for unrecognized encodings. Delay-slot `_` prefixes are
    context-dependent and not part of the single-word mnemonic.
    """
    word &= 0xFFFF
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF

    if top == 0x0:
        exact = _G0_EXACT.get(word)
        if exact is not None:
            return exact
        simple = _G0_LOW.get(low)
        if simple is not None:
            return simple
        if low == 0x2 and m in _CTRL_REGS:
            return "stc"
        if low == 0x3:
            if m == 0x0:
                return "bsrf"
            if m == 0x2:
                return "braf"
            if m == 0x8:
                return "pref"
        if low == 0x9:
            if m == 0x2:
                return "movt"
            if m == 0x3:
                return "movrt"
        if low == 0xA:
            if m in _SYS_REGS:
                return "sts"
            if m == 0x4:
                return "stc"
        if low == 0xB and m == 0x7:
            return "rtv/n"
        return "unknown"
    if top == 0x1:
        return "mov.l"
    if top == 0x2:
        return _G2_LOW.get(low, "unknown")
    if top == 0x3:
        return _G3_LOW.get(low, "unknown")
    if top == 0x4:
        unary = _G4_UNARY.get((low, m))
        if unary is not None:
            return unary
        if low == 0x2 and m in _SYS_REGS:
            return "sts.l"
        if low == 0x3 and m in _CTRL_REGS:
            return "stc.l"
        if low == 0x4:
            if m == 0x8:
                return "divu"
            if m == 0x9:
                return "divs"
        if low == 0x6 and m in _SYS_REGS:
            return "lds.l"
        if low == 0x7 and m in _CTRL_REGS:
            return "ldc.l"
        if low == 0xA:
            if m in _SYS_REGS:
                return "lds"
            if m == 0x4:
                return "ldc"
        if low == 0xB:
            if m == 0x0:
                return "jsr"
            if m == 0x1:
                return "tas.b"
            if m == 0x2:
                return "jmp"
            if m == 0x4:
                return "jsr/n"
        if low == 0xC:
            return "shad"
        if low == 0xD:
            return "shld"
        if low == 0xE and m in _CTRL_REGS:
            return "ldc"
        if low == 0xF:
            return "mac.w"
        return "unknown"
    if top == 0x5:
        return "mov.l"
    if top == 0x6:
        return _G6_LOW[low]
    if top == 0x7:
        return "add"
    if top == 0x8:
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
    if top == 0x9:
        return "mov.w"
    if top == 0xA:
        return "bra"
    if top == 0xB:
        return "bsr"
    if top == 0xC:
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
    if top == 0xD:
        return "mov.l"
    if top == 0xE:
        return "mov"
    # top == 0xF
    if low in _GF_BIN:
        return _GF_BIN[low]
    if 0x6 <= low <= 0xB:
        return "fmov.s"
    if low == 0xC:
        return "fmov"
    if low == 0xD:
        return _GF_UNARY_M.get(m, "unknown")
    if low == 0xE:
        return "fmac"
    return "unknown"


def _fmt_hex(value: int, *, signed: bool = False) -> str:
    if signed and value < 0:
        return f"-0x{-value:x}"
    return f"0x{value:x}"


def _format_insn(word: int, pc: int, *, normalized: bool, next_word: int | None = None) -> str:
    word &= 0xFFFF
    top = word >> 12
    n = (word >> 8) & 0xF
    m = (word >> 4) & 0xF
    low = word & 0xF
    rn = f"r{n}"
    rm = f"r{m}"

    if top == 0x0:
        exact = _G0_EXACT.get(word)
        if exact is not None:
            return exact
        if low == 0x0:
            if normalized:
                return f"movi20 #,{rn}"
            if next_word is not None:
                imm20 = sext((m << 16) | (next_word & 0xFFFF), 20)
                return f"movi20 #{_fmt_hex(imm20, signed=True)},{rn}"
            return f"movi20 #{_fmt_hex(m)},{rn}"
        if low == 0x1:
            if normalized:
                return f"movi20s #,{rn}"
            if next_word is not None:
                imm20 = sext((m << 16) | (next_word & 0xFFFF), 20) << 8
                return f"movi20s #{_fmt_hex(imm20, signed=True)},{rn}"
            return f"movi20s #{_fmt_hex(m)},{rn}"
        if low == 0x2 and m in _CTRL_REGS:
            return f"stc {_CTRL_REGS[m]},{rn}"
        if low == 0x3:
            if m == 0x0:
                return f"bsrf {rn}"
            if m == 0x2:
                return f"braf {rn}"
            if m == 0x8:
                return f"pref @{rn}"
        if low in (0x4, 0x5, 0x6):
            return f"{_G0_LOW[low]} {rm},@(r0,{rn})"
        if low == 0x7:
            return f"mul.l {rm},{rn}"
        if low == 0x9:
            if m == 0x2:
                return f"movt {rn}"
            if m == 0x3:
                return f"movrt {rn}"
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
    elif top == 0x1:
        disp = "#" if normalized else _fmt_hex(low * 4)
        return f"mov.l {rm},@({disp},{rn})"
    elif top == 0x2:
        mn = _G2_LOW.get(low)
        if mn is not None:
            if low in (0x0, 0x1, 0x2):
                return f"{mn} {rm},@{rn}"
            if low in (0x4, 0x5, 0x6):
                return f"{mn} {rm},@-{rn}"
            return f"{mn} {rm},{rn}"
    elif top == 0x3:
        mn = _G3_LOW.get(low)
        if mn is not None:
            return f"{mn} {rm},{rn}"
    elif top == 0x4:
        unary = _G4_UNARY.get((low, m))
        if unary is not None:
            return f"{unary} {rn}"
        if low == 0x2 and m in _SYS_REGS:
            return f"sts.l {_SYS_REGS[m]},@-{rn}"
        if low == 0x3 and m in _CTRL_REGS:
            return f"stc.l {_CTRL_REGS[m]},@-{rn}"
        if low == 0x4:
            if m == 0x8:
                return f"divu r0,{rn}"
            if m == 0x9:
                return f"divs r0,{rn}"
        if low == 0x6 and m in _SYS_REGS:
            return f"lds.l @{rn}+,{_SYS_REGS[m]}"
        if low == 0x7 and m in _CTRL_REGS:
            return f"ldc.l @{rn}+,{_CTRL_REGS[m]}"
        if low == 0xA:
            if m in _SYS_REGS:
                return f"lds {rn},{_SYS_REGS[m]}"
            if m == 0x4:
                return f"ldc {rn},tbr"
        if low == 0xB:
            if m == 0x0:
                return f"jsr @{rn}"
            if m == 0x1:
                return f"tas.b @{rn}"
            if m == 0x2:
                return f"jmp @{rn}"
            if m == 0x4:
                return f"jsr/n @{rn}"
        if low == 0xC:
            return f"shad {rm},{rn}"
        if low == 0xD:
            return f"shld {rm},{rn}"
        if low == 0xE and m in _CTRL_REGS:
            return f"ldc {rn},{_CTRL_REGS[m]}"
        if low == 0xF:
            return f"mac.w @{rm}+,@{rn}+"
    elif top == 0x5:
        disp = "#" if normalized else _fmt_hex(low * 4)
        return f"mov.l @({disp},{rm}),{rn}"
    elif top == 0x6:
        mn = _G6_LOW[low]
        if low in (0x0, 0x1, 0x2):
            return f"{mn} @{rm},{rn}"
        if low in (0x4, 0x5, 0x6):
            return f"{mn} @{rm}+,{rn}"
        return f"{mn} {rm},{rn}"
    elif top == 0x7:
        imm = "#" if normalized else f"#{_fmt_hex(sext(word & 0xFF, 8), signed=True)}"
        return f"add {imm},{rn}"
    elif top == 0x8:
        if n in (0x0, 0x1):
            scale = 1 << n
            disp = "#" if normalized else _fmt_hex(low * scale)
            return f"{'mov.b' if n == 0 else 'mov.w'} r0,@({disp},{rm})"
        if n in (0x4, 0x5):
            scale = 1 << (n - 0x4)
            disp = "#" if normalized else _fmt_hex(low * scale)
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
            imm = "#" if normalized else f"#{_fmt_hex(sext(word & 0xFF, 8), signed=True)}"
            return f"cmp/eq {imm},r0"
        br = _G8_BRANCH.get(n)
        if br is not None:
            if normalized:
                return f"{br} #"
            target = (pc + 4 + sext(word & 0xFF, 8) * 2) & MASK
            return f"{br} 0x{target:08x}"
    elif top == 0x9:
        if normalized:
            return f"mov.w @(#,pc),{rn}"
        target = (pc + 4 + (word & 0xFF) * 2) & MASK
        return f"mov.w @(0x{target:08x}),{rn}"
    elif top in (0xA, 0xB):
        mn = "bra" if top == 0xA else "bsr"
        if normalized:
            return f"{mn} #"
        target = (pc + 4 + sext(word & 0xFFF, 12) * 2) & MASK
        return f"{mn} 0x{target:08x}"
    elif top == 0xC:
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
    elif top == 0xD:
        if normalized:
            return f"mov.l @(#,pc),{rn}"
        target = ((pc & ~3) + 4 + (word & 0xFF) * 4) & MASK
        return f"mov.l @(0x{target:08x}),{rn}"
    elif top == 0xE:
        imm = "#" if normalized else f"#{_fmt_hex(sext(word & 0xFF, 8), signed=True)}"
        return f"mov {imm},{rn}"
    elif top == 0xF:
        frn = f"fr{n}"
        frm = f"fr{m}"
        if low in _GF_BIN:
            return f"{_GF_BIN[low]} {frm},{frn}"
        if low == 0x6:
            return f"fmov.s @(r0,{rm}),{frn}"
        if low == 0x7:
            return f"fmov.s {frm},@(r0,{rn})"
        if low == 0x8:
            return f"fmov.s @{rm},{frn}"
        if low == 0x9:
            return f"fmov.s @{rm}+,{frn}"
        if low == 0xA:
            return f"fmov.s {frm},@{rn}"
        if low == 0xB:
            return f"fmov.s {frm},@-{rn}"
        if low == 0xC:
            return f"fmov {frm},{frn}"
        if low == 0xD:
            if m == 0x0:
                return f"fsts fpul,{frn}"
            if m == 0x1:
                return f"flds {frn},fpul"
            if m == 0x2:
                return f"float fpul,{frn}"
            if m == 0x3:
                return f"ftrc {frn},fpul"
            if m in _GF_UNARY_M:
                return f"{_GF_UNARY_M[m]} {frn}"
        if low == 0xE:
            return f"fmac fr0,{frm},{frn}"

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
