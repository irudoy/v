"""Offline static linter for tracked Renesas SH-2E GAS assembly sources."""

from __future__ import annotations

import argparse
import ast
import operator
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

ROOT = Path(__file__).resolve().parents[1]

EXCLUDED_DIRS = frozenset({".git", ".venv", ".kb", "__pycache__", "tmp", "dist", "build", "refs"})
ASM_SUFFIXES = frozenset({".s", ".S"})

DELAYED_CONTROL_MNEMONICS = frozenset(
    {"bra", "bsr", "braf", "bsrf", "jmp", "jsr", "rts", "rte", "bt/s", "bf/s"}
)
# Renesas SH-2E slot-illegal instructions (excluding PC-relative loads handled separately).
FORBIDDEN_DELAY_SLOT_MNEMONICS = DELAYED_CONTROL_MNEMONICS | frozenset({"bt", "bf", "trapa"})

_LABEL_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.$\\]+):\s*(?P<rest>.*)$")
_NUMERIC_LABEL_RE = re.compile(r"^[0-9]+$")
_IDENT_RE = re.compile(r"(?<![A-Za-z0-9_.$])\.?[A-Za-z_][A-Za-z0-9_.$]*")
_DISABLE_RE = re.compile(r"sh2e-lint:\s*disable=([a-z0-9,-]+)", re.IGNORECASE)
_COND_CMP_RE = re.compile(
    r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<op>==|!=)\s*(?P<val>-?(?:0x[0-9a-fA-F]+|[0-9]+))$"
)
_PC_REL_RE = re.compile(
    r"^(?P<op>mov\.[wl]|mova)\s+(?P<src>.+?)\s*,\s*(?P<reg>r(?:1[0-5]|[0-9])|sp)$", re.IGNORECASE
)
_PC_REL_EXPLICIT_SRC_RE = re.compile(r"^@\(\s*(?P<target>[^,)]+?)\s*,\s*pc\s*\)$", re.IGNORECASE)
_SYMBOL_TARGET_RE = re.compile(r"^\.?[A-Za-z_][A-Za-z0-9_.$]*$")
_REGISTER_NAME_RE = re.compile(
    r"^(?:r(?:1[0-5]|[0-9])|sp|fr(?:1[0-5]|[0-9])|dr(?:0|2|4|6|8|10|12|14)|"
    r"pc|pr|sr|gbr|vbr|mach|macl|fpscr|fpul)$",
    re.IGNORECASE,
)
_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|/\*|//|!')
_STMT_SPLIT_RE = re.compile(r'(?:[^";]|"(?:\\.|[^"\\])*")+')
_EQU_SET_RE = re.compile(
    r"^\.(?:equ|set)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*,\s*(?P<expr>.+)$", re.IGNORECASE
)
_GLOBAL_RE = re.compile(r"^\.(?:global|globl)\s+(?P<names>.+)$", re.IGNORECASE)
_ALIGN_RE = re.compile(r"^\.(?P<kind>balign|p2align|align)\s+(?P<val>[^,]+)", re.IGNORECASE)
_ORG_RE = re.compile(r"^\.org\s+(?P<expr>[^,]+)", re.IGNORECASE)
_SECTION_RE = re.compile(r"^\.(?:section|text|data|rodata|bss)\b", re.IGNORECASE)
_DATA_DIRECTIVE_RE = re.compile(
    r"^\.(?P<kind>long|int|word|short|hword|byte|ascii|asciz|string|space|skip|zero)\b"
    r"\s*(?P<args>.*)$",
    re.IGNORECASE,
)
_NON_EMITTING_RE = re.compile(
    r"^\.(?:equ|set|globa?l|local|type|size|file|ident|include|extern|weak)$", re.IGNORECASE
)
_REF_DIRECTIVE_RE = re.compile(
    r"^\.(?:long|int|word|short|hword|byte|equ|set|size|org|space|skip|zero)$", re.IGNORECASE
)
_COND_OPEN_RE = re.compile(r"^(?:#if(?:n?def)?|\.if(?:n?def|eq|ne|n?b)?)$", re.IGNORECASE)
_KNOWN_SH2E_RE = re.compile(
    r"^(?:add[cv]?|and(?:\.b)?|bf(?:/s)?|braf?|bsrf?|bt(?:/s)?|clrmac|clrt|"
    r"cmp/(?:eq|ge|gt|hi|hs|pl|pz|str)|div0[su]|div1|dmul[su]\.l|dt|ext[su]\.[bw]|"
    r"fabs|fadd|fcmp/(?:eq|gt)|fdiv|fldi[01]|flds|float|fmac|fmov(?:\.s)?|fmul|fneg|"
    r"fsts|fsub|ftrc|jmp|jsr|ld[cs](?:\.l)?|mac\.[wl]|mov(?:\.[bwl])?|mova|movt|"
    r"mul\.l|mul[su]\.w|negc?|nop|not|or(?:\.b)?|rotc?[lr]|rte|rts|sett|sha[lr]|"
    r"shl[lr](?:2|8|16)?|sleep|st[cs](?:\.l)?|sub[cv]?|swap\.[bw]|tas\.b|trapa|"
    r"tst(?:\.b)?|xor(?:\.b)?|xtrct)$"
)

_UNARY_OPS: dict[type[ast.unaryop], Callable[[int], int]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Invert: operator.invert,
}
_BINARY_OPS: dict[type[ast.operator], Callable[[int, int], int]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
    ast.BitXor: operator.xor,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
}

CondAtom = tuple[str, str, int]
CondPath = tuple[tuple[int, int, CondAtom | None], ...]
PendingDelay = tuple[int, str, CondPath]
Region = tuple[int, int]


@dataclass(frozen=True)
class Diagnostic:
    path: Path
    line: int
    code: str
    message: str


@dataclass(frozen=True)
class _LabelDef:
    line: int
    region: Region
    offset: int | None
    cond: CondPath


@dataclass(frozen=True)
class _PcRelRef:
    line: int
    op: str
    width: int
    label: str
    region: Region
    offset: int
    cond: CondPath


@dataclass
class _CondFrame:
    frame_id: int
    branch_index: int
    saved_delay_slot: PendingDelay | None
    atom: CondAtom | None
    exit_delay: PendingDelay | None = None
    had_else: bool = False


def _parse_cond_atom(directive: str, arg: str) -> CondAtom | None:
    cleaned = arg.strip()
    if directive in ("#ifdef", ".ifdef") and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cleaned):
        return (cleaned, "def", 1)
    if directive in ("#ifndef", ".ifndef") and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", cleaned):
        return (cleaned, "def", 0)
    if directive in ("#if", "#elif", ".if", ".elseif") and (m := _COND_CMP_RE.fullmatch(cleaned)):
        return (str(m.group("name")), str(m.group("op")), int(str(m.group("val")), 0))
    return None


def _conds_compatible(left: CondPath, right: CondPath) -> bool:
    right_branches = {fid: branch for fid, branch, _ in right}
    if any(right_branches.get(fid, branch) != branch for fid, branch, _ in left):
        return False
    for _, _, a in left:
        if a is None:
            continue
        for _, _, b in right:
            if b is None or a[0] != b[0]:
                continue
            if (a[1] == b[1] and a[1] in ("def", "==") and a[2] != b[2]) or (
                (a[1], b[1]) in (("==", "!="), ("!=", "==")) and a[2] == b[2]
            ):
                return False
    return True


def _eval_expr(expr: str, symbols: dict[str, int]) -> int | None:
    cleaned = expr.strip()
    if not cleaned:
        return None
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return None

    def _walk(node: ast.AST) -> int | None:
        if isinstance(node, ast.Expression):
            return _walk(node.body)
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, int)
            and not isinstance(node.value, bool)
        ):
            return int(node.value)
        if isinstance(node, ast.Name):
            return symbols.get(node.id)
        if isinstance(node, ast.UnaryOp):
            fn, val = _UNARY_OPS.get(type(node.op)), _walk(node.operand)
            return fn(val) if fn is not None and val is not None else None
        if isinstance(node, ast.BinOp):
            fn, lhs, rhs = _BINARY_OPS.get(type(node.op)), _walk(node.left), _walk(node.right)
            return fn(lhs, rhs) if fn is not None and lhs is not None and rhs is not None else None
        return None

    return _walk(tree)


def _check_hygiene(
    rel_path: Path, text: str
) -> tuple[list[str], dict[int, frozenset[str]], list[Diagnostic]]:
    diagnostics: list[Diagnostic] = []
    if "\r" in text:
        for line_no, raw_line in enumerate(text.splitlines(keepends=True), 1):
            if "\r" in raw_line:
                diagnostics.append(Diagnostic(rel_path, line_no, "crlf", "CRLF line ending"))
                break
        text = text.replace("\r\n", "\n").replace("\r", "\n")

    if not text.endswith("\n"):
        diagnostics.append(
            Diagnostic(rel_path, text.count("\n") + 1, "missing-final-newline", "no final newline")
        )

    lines = text.splitlines()
    disabled_by_line: dict[int, frozenset[str]] = {}
    for line_no, raw_line in enumerate(lines, 1):
        disabled = frozenset(
            code
            for m in _DISABLE_RE.finditer(raw_line)
            for item in str(m.group(1)).split(",")
            if (code := item.strip().lower())
        )
        if disabled:
            disabled_by_line[line_no] = disabled
        if raw_line and raw_line[-1] in (" ", "\t") and "trailing-whitespace" not in disabled:
            diagnostics.append(
                Diagnostic(rel_path, line_no, "trailing-whitespace", "trailing whitespace")
            )
        indent = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
        if "\t" in indent and " " in indent and "mixed-indentation" not in disabled:
            diagnostics.append(
                Diagnostic(rel_path, line_no, "mixed-indentation", "mixed tabs and spaces")
            )
    return lines, disabled_by_line, diagnostics


def _strip_comments(raw_line: str, *, in_block: bool) -> tuple[str, bool, bool]:
    """Strip C and SH GAS comments outside double-quoted string literals."""
    if in_block:
        end = raw_line.find("*/")
        if end == -1:
            return "", True, False
        raw_line = raw_line[end + 2 :]
    is_cpp = raw_line.lstrip(" \t").startswith("#")
    out: list[str] = []
    pos = 0
    for match in _COMMENT_RE.finditer(raw_line):
        if match.start() < pos or match.group(0).startswith('"'):
            continue
        tok = match.group(0)
        if tok == "/*":
            out.append(raw_line[pos : match.start()])
            end = raw_line.find("*/", match.end())
            if end == -1:
                return "".join(out), True, is_cpp
            pos = end + 2
        elif tok == "//" or not is_cpp:
            out.append(raw_line[pos : match.start()])
            return "".join(out), False, is_cpp
    out.append(raw_line[pos:])
    return "".join(out), False, is_cpp


def _strip_and_split_line(raw_line: str, *, in_block: bool) -> tuple[list[str], bool]:
    """Strip comments and split non-preprocessor SH GAS statements on unquoted `;`."""
    cleaned, in_block, is_cpp = _strip_comments(raw_line, in_block=in_block)
    if is_cpp or ";" not in cleaned:
        return ([s] if (s := cleaned.strip()) else []), in_block
    return [s for m in _STMT_SPLIT_RE.finditer(cleaned) if (s := m.group(0).strip())], in_block


def _pc_relative_target(stmt: str) -> tuple[str, int, str] | None:
    match = _PC_REL_RE.match(stmt)
    if match is None:
        return None
    op = str(match.group("op")).lower()
    width = 2 if op == "mov.w" else 4
    src = str(match.group("src")).strip()
    if (explicit := _PC_REL_EXPLICIT_SRC_RE.match(src)) is not None:
        return op, width, str(explicit.group("target")).strip()
    if "@" in src or src.startswith("#") or _REGISTER_NAME_RE.match(src) is not None:
        return None
    return op, width, src


def _align_bytes(kind: str, val: int, *, patches_dialect: bool) -> int | None:
    if val < 0:
        return None
    if kind == "balign" or (kind == "align" and patches_dialect):
        return val if val > 0 else 1
    return 1 << val if val <= 16 else None


@dataclass
class _LintState:
    rel_path: Path
    patches_dialect: bool
    disabled_by_line: dict[int, frozenset[str]]
    diagnostics: list[Diagnostic]
    symbols: dict[str, int] = field(default_factory=dict)
    macros: set[str] = field(default_factory=set)
    globals_exported: set[str] = field(default_factory=set)
    labels_by_name: dict[str, list[_LabelDef]] = field(default_factory=dict)
    referenced_idents: set[str] = field(default_factory=set)
    pc_rel_refs: list[_PcRelRef] = field(default_factory=list)
    cond_stack: list[_CondFrame] = field(default_factory=list)
    next_frame_id: int = 0
    in_macro: bool = False
    rept_depth: int = 0
    section_id: int = 0
    region: Region = (0, 0)
    next_subregion: int = 1
    offset: int | None = 0
    in_code: bool = False
    explicit_align: int = 4
    pending_delay: PendingDelay | None = None

    def emit(self, line_no: int, code: str, message: str) -> None:
        if code not in self.disabled_by_line.get(line_no, frozenset()):
            self.diagnostics.append(Diagnostic(self.rel_path, line_no, code, message))

    def current_cond(self) -> CondPath:
        return tuple((f.frame_id, f.branch_index, f.atom) for f in self.cond_stack)

    def check_delay_terminated(self, line_no: int) -> None:
        if self.pending_delay is not None:
            src_line, mnem, src_cond = self.pending_delay
            if _conds_compatible(src_cond, self.current_cond()):
                self.emit(
                    line_no,
                    "delay-slot-missing",
                    f"delayed transfer '{mnem}' at line {src_line} has no delay-slot instruction",
                )
                self.pending_delay = None

    def handle_conditional(self, directive: str, arg: str) -> bool:
        if _COND_OPEN_RE.match(directive):
            self.referenced_idents.update(_IDENT_RE.findall(arg))
            self.next_frame_id += 1
            self.cond_stack.append(
                _CondFrame(
                    self.next_frame_id, 0, self.pending_delay, _parse_cond_atom(directive, arg)
                )
            )
        elif directive in ("#elif", "#else", ".elseif", ".else"):
            is_elif = directive in ("#elif", ".elseif")
            if is_elif:
                self.referenced_idents.update(_IDENT_RE.findall(arg))
            if self.cond_stack:
                frame = self.cond_stack[-1]
                frame.exit_delay = frame.exit_delay or self.pending_delay
                frame.branch_index += 1
                frame.had_else = frame.had_else or not is_elif
                self.pending_delay = frame.saved_delay_slot
                frame.atom = _parse_cond_atom(directive, arg) if is_elif else None
        elif directive in ("#endif", ".endif"):
            if self.cond_stack:
                frame = self.cond_stack.pop()
                if self.pending_delay is None:
                    self.pending_delay = frame.exit_delay or (
                        frame.saved_delay_slot if not frame.had_else else None
                    )
        elif directive.startswith("#"):
            self.referenced_idents.update(_IDENT_RE.findall(arg))
            return True
        else:
            return False
        self.offset = None
        return True

    def handle_macro_or_rept(self, head: str, arg: str, line_no: int) -> bool:
        if head in (".macro", ".endm"):
            self.check_delay_terminated(line_no)
            self.in_macro = head == ".macro"
            if (
                self.in_macro
                and arg
                and (name := arg.split(",", 1)[0].split(None, 1)[0].strip().lower())
            ):
                self.macros.add(name)
            self.offset = None
            return True
        if head in (".rept", ".endr"):
            self.check_delay_terminated(line_no)
            self.rept_depth = (
                self.rept_depth + 1 if head == ".rept" else max(0, self.rept_depth - 1)
            )
            self.offset = None
            return True
        return False

    def strip_labels(self, stmt: str, line_no: int) -> str:
        remaining = stmt
        while (label_match := _LABEL_RE.match(remaining)) is not None:
            name = str(label_match.group("name"))
            remaining = str(label_match.group("rest")).strip()
            if not self.in_macro and "\\" not in name and _NUMERIC_LABEL_RE.match(name) is None:
                cond = self.current_cond()
                existing = self.labels_by_name.setdefault(name, [])
                for prev in existing:
                    if _conds_compatible(prev.cond, cond):
                        self.emit(
                            line_no,
                            "duplicate-label",
                            f"duplicate label '{name}' (first defined at line {prev.line})",
                        )
                        break
                existing.append(_LabelDef(line_no, self.region, self.offset, cond))
            if not remaining:
                break
        return remaining

    def _handle_org(self, expr: str, line_no: int) -> None:
        self.check_delay_terminated(line_no)
        if (val := _eval_expr(expr, self.symbols)) is not None:
            self.region, self.offset = (self.section_id, 0), val
            self.explicit_align = 4 if val % 4 == 0 else (2 if val % 2 == 0 else 1)
        else:
            self.region = (self.section_id, self.next_subregion)
            self.next_subregion += 1
            self.offset, self.explicit_align = 0, 4
        self.in_code = False

    def _handle_align(self, kind: str, raw_val: str, line_no: int) -> None:
        self.check_delay_terminated(line_no)
        val = _eval_expr(raw_val, self.symbols)
        align = (
            _align_bytes(kind, val, patches_dialect=self.patches_dialect)
            if val is not None
            else None
        )
        if align is not None and align > 0:
            self.explicit_align = max(self.explicit_align, align)
            if self.offset is not None and (rem := self.offset % align):
                self.offset += align - rem
        else:
            self.offset = None

    def handle_directive(self, stmt: str, line_no: int) -> None:
        head = stmt.split(None, 1)[0].lower()
        if _NON_EMITTING_RE.match(head):
            if (m := _EQU_SET_RE.match(stmt)) and (
                val := _eval_expr(m.group("expr"), self.symbols)
            ) is not None:
                self.symbols[m.group("name")] = val
            elif m := _GLOBAL_RE.match(stmt):
                self.globals_exported.update(
                    n for item in m.group("names").split(",") if (n := item.strip())
                )
        elif _SECTION_RE.match(stmt):
            self.check_delay_terminated(line_no)
            self.section_id += 1
            self.region, self.offset, self.in_code, self.explicit_align = (
                (self.section_id, 0),
                0,
                False,
                4,
            )
        elif m := _ORG_RE.match(stmt):
            self._handle_org(m.group("expr"), line_no)
        elif m := _ALIGN_RE.match(stmt):
            self._handle_align(m.group("kind").lower(), m.group("val"), line_no)
        elif m := _DATA_DIRECTIVE_RE.match(stmt):
            self._handle_data(m.group("kind").lower(), m.group("args"), line_no)
        else:
            self.offset = None

    def _check_pool_alignment(self, kind: str, width: int, line_no: int) -> None:
        if self.in_macro or self.rept_depth > 0:
            return
        if self.offset is not None and self.offset % width != 0:
            code = "unaligned-long-pool" if width == 4 else "unaligned-word-pool"
            self.emit(
                line_no, code, f".{kind} at offset {self.offset:#x} is not {width}-byte aligned"
            )
        elif width == 4 and self.in_code and self.explicit_align < 4:
            self.emit(
                line_no,
                "missing-pool-alignment",
                f".{kind} literal pool after instructions lacks .balign 4 / .align",
            )

    def _advance_space(self, raw_args: str) -> None:
        size = _eval_expr(raw_args.split(",", 1)[0], self.symbols)
        if size is None or size < 0:
            self.offset, self.explicit_align = None, 1
            return
        if self.offset is not None:
            self.offset += size
        if size % 4 != 0:
            self.explicit_align = min(self.explicit_align, 2 if size % 2 == 0 else 1)

    def _handle_data(self, kind: str, raw_args: str, line_no: int) -> None:
        self.check_delay_terminated(line_no)
        if kind in ("long", "int"):
            count = max(1, sum(1 for item in raw_args.split(",") if item.strip()))
            self._check_pool_alignment(kind, 4, line_no)
            if self.offset is not None:
                self.offset += 4 * count
        elif kind in ("word", "short", "hword"):
            count = max(1, sum(1 for item in raw_args.split(",") if item.strip()))
            self._check_pool_alignment(kind, 2, line_no)
            if self.offset is not None:
                self.offset += 2 * count
            self.explicit_align = min(self.explicit_align, 2)
        elif kind == "byte":
            count = max(1, sum(1 for item in raw_args.split(",") if item.strip()))
            if self.offset is not None:
                self.offset += count
            self.explicit_align = 1
        elif kind in ("space", "skip", "zero"):
            self._advance_space(raw_args)
        else:
            self.offset, self.explicit_align = None, 1
        self.in_code = False

    def handle_instruction(self, stmt: str, line_no: int) -> None:
        mnemonic = stmt.split(None, 1)[0].lower()
        pc_rel = _pc_relative_target(stmt)
        cur_cond = self.current_cond()
        if self.pending_delay is not None and _conds_compatible(self.pending_delay[2], cur_cond):
            src_line, src_mnem, _ = self.pending_delay
            if mnemonic in FORBIDDEN_DELAY_SLOT_MNEMONICS:
                self.emit(
                    line_no,
                    "delay-slot-branch",
                    f"'{mnemonic}' is illegal in the delay slot of '{src_mnem}' (line {src_line})",
                )
            elif pc_rel is not None:
                self.emit(
                    line_no,
                    "delay-slot-pc-relative",
                    f"PC-relative '{pc_rel[0]}' is illegal in the delay slot of "
                    f"'{src_mnem}' (line {src_line})",
                )
            self.pending_delay = None
        elif mnemonic in DELAYED_CONTROL_MNEMONICS:
            self.pending_delay = (line_no, mnemonic, cur_cond)

        if (
            pc_rel is not None
            and not self.in_macro
            and self.offset is not None
            and _SYMBOL_TARGET_RE.fullmatch(pc_rel[2]) is not None
        ):
            op, width, target = pc_rel
            self.pc_rel_refs.append(
                _PcRelRef(line_no, op, width, target, self.region, self.offset, self.current_cond())
            )

        if self.in_macro or mnemonic in self.macros or _KNOWN_SH2E_RE.match(mnemonic) is None:
            self.offset, self.explicit_align = None, 1
        else:
            if self.offset is not None:
                self.offset += 2
            self.in_code, self.explicit_align = True, 2

    def finalize(self, total_lines: int) -> None:
        self.check_delay_terminated(total_lines or 1)
        for ref in self.pc_rel_refs:
            defs = [
                d
                for d in self.labels_by_name.get(ref.label, ())
                if d.region == ref.region
                and d.offset is not None
                and _conds_compatible(ref.cond, d.cond)
            ]
            if len(defs) != 1 or defs[0].offset is None:
                continue
            target_off = defs[0].offset
            base = ((ref.offset + 4) & ~3) if ref.width == 4 else (ref.offset + 4)
            max_disp, delta = 255 * ref.width, target_off - base
            if delta < 0:
                self.emit(
                    ref.line,
                    "pc-relative-backward",
                    f"PC-relative {ref.op} target '{ref.label}' is not reachable forward "
                    f"(delta={delta})",
                )
            elif target_off % ref.width != 0:
                self.emit(
                    ref.line,
                    "pc-relative-misaligned",
                    f"PC-relative {ref.op} target '{ref.label}' at offset {target_off:#x} "
                    f"is not {ref.width}-byte aligned",
                )
            elif delta > max_disp:
                self.emit(
                    ref.line,
                    "pc-relative-out-of-range",
                    f"PC-relative {ref.op} target '{ref.label}' is {delta} bytes ahead "
                    f"(max {max_disp})",
                )

        for name, defs in self.labels_by_name.items():
            if (
                name.startswith(".L")
                and name not in self.globals_exported
                and name not in self.referenced_idents
            ):
                self.emit(
                    defs[0].line, "unused-local-label", f"local label '{name}' is never referenced"
                )


def lint_source(rel_path: Path, raw_bytes: bytes) -> list[Diagnostic]:
    """Run all static SH-2E lint checks on one assembly source."""
    if not raw_bytes:
        return []
    lines, disabled_by_line, diagnostics = _check_hygiene(rel_path, raw_bytes.decode("utf-8"))
    state = _LintState(
        rel_path=rel_path,
        patches_dialect=bool(rel_path.parts) and rel_path.parts[0] == "patches",
        disabled_by_line=disabled_by_line,
        diagnostics=diagnostics,
    )
    in_block = False
    for line_no, raw_line in enumerate(lines, 1):
        stmts, in_block = _strip_and_split_line(raw_line, in_block=in_block)
        for raw_stmt in stmts:
            if raw_stmt.startswith("#"):
                cpp_parts = re.sub(r"^#\s+", "#", raw_stmt).split(None, 1)
                state.handle_conditional(
                    cpp_parts[0].lower(), cpp_parts[1] if len(cpp_parts) > 1 else ""
                )
                continue
            if not (stmt := state.strip_labels(raw_stmt, line_no)):
                continue
            stmt_parts = stmt.split(None, 1)
            head, arg = stmt_parts[0].lower(), (stmt_parts[1] if len(stmt_parts) > 1 else "")
            if state.handle_conditional(head, arg) or state.handle_macro_or_rept(
                head, arg, line_no
            ):
                continue
            if arg and (not stmt.startswith(".") or _REF_DIRECTIVE_RE.match(head)):
                state.referenced_idents.update(_IDENT_RE.findall(arg))
            if stmt.startswith("."):
                state.handle_directive(stmt, line_no)
            else:
                state.handle_instruction(stmt, line_no)

    state.finalize(len(lines))
    return sorted(state.diagnostics, key=lambda d: (d.path.as_posix(), d.line, d.code))


def _is_excluded(rel_path: Path) -> bool:
    return any(part in EXCLUDED_DIRS for part in rel_path.parts)


def discover_asm_files(root: Path) -> list[Path]:
    git_bin = shutil.which("git")
    if (root / ".git").exists() and git_bin is not None:
        proc = subprocess.run(  # noqa: S603
            [
                git_bin,
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                "*.s",
                "*.S",
            ],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            return sorted(
                {
                    rel
                    for raw in proc.stdout.split(b"\0")
                    if raw
                    for rel in (Path(raw.decode("utf-8", errors="surrogateescape")),)
                    if (root / rel).is_file()
                    and not (root / rel).is_symlink()
                    and not _is_excluded(rel)
                }
            )

    return sorted(
        path.relative_to(root)
        for path in root.rglob("*")
        if path.suffix in ASM_SUFFIXES
        and path.is_file()
        and not path.is_symlink()
        and not _is_excluded(path.relative_to(root))
    )


def check_files(root: Path, explicit_paths: list[str] | None = None) -> list[Diagnostic]:
    resolved_root = root.resolve()
    if explicit_paths is None:
        candidates = discover_asm_files(resolved_root)
    else:
        seen: set[Path] = set()
        for raw in explicit_paths:
            path = Path(raw)
            candidate = path if path.is_absolute() else root / path
            if not candidate.exists() and not path.is_absolute():
                candidate = path
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if not resolved.is_file() or resolved.suffix not in ASM_SUFFIXES:
                continue
            try:
                rel = resolved.relative_to(resolved_root)
            except ValueError:
                continue
            if not _is_excluded(rel):
                seen.add(rel)
        candidates = sorted(seen)

    return [
        diag for rel in candidates for diag in lint_source(rel, (resolved_root / rel).read_bytes())
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root to scan")
    parser.add_argument("paths", nargs="*", help="Optional SH-2E assembly files to lint")
    args = parser.parse_args(argv)

    diagnostics = check_files(args.root, args.paths or None)
    if diagnostics:
        for item in diagnostics:
            sys.stderr.write(f"{item.path.as_posix()}:{item.line}: [{item.code}] {item.message}\n")
        sys.stderr.write(f"check_sh2e_asm: {len(diagnostics)} issue(s) found\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
