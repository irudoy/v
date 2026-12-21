"""SH-2E assembly source preprocessing, parsing, and literal extraction helpers."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re
import sys

LABEL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):$")
# `.include "<name>"` names a generated header of this directory. Its
# `#define NAME value` lines whose value is one number define symbols that
# later statements write in place of the number; a define of another value
# serves C alone.
INCLUDE_RE = re.compile(r'^\.include\s+"(?P<name>[A-Za-z0-9_.-]+\.h)"$')
EQU_RE = re.compile(r"^\.equ\s+(?P<name>[A-Z][A-Z0-9_]*)\s*,\s*(?P<expr>.+)$")
IF_RE = re.compile(r"^\.if\s+(?P<expr>.+)$")
DEFINE_RE = re.compile(r"^#define\s+(?P<name>[A-Z][A-Z0-9_]*)\s+(?P<value>.+)$")
SYMBOL_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9_]*(?![A-Za-z0-9_])")
DIRECTIVE_EXPR_RE = re.compile(
    r"^(?P<prefix>\.(?:org|long|word|byte)\s+|(?:bra|bsr)\s+)(?P<body>.+)$",
    re.IGNORECASE,
)
INCLUDE_DIR = Path(__file__).resolve().parent
REGISTER_RE = re.compile(r"\b(?:r(?:1[0-5]|[0-9])|pr|gbr|sr|mach|macl)\b")
CONTROL_RE = re.compile(r"^(bra|bsr|bt|bf|jmp|jsr|rts)\b", re.IGNORECASE)
PC_RELATIVE_RE = re.compile(
    r"^(mov\.(?P<width>[wl])|mova)\s+"
    r"@\((?P<label>[A-Za-z_][A-Za-z0-9_]*),\s*pc\),"
    r"(?P<register>r(?:1[0-5]|[0-9]))$",
    re.IGNORECASE,
)
DIRECT_BRANCH_MNEMONICS = frozenset({
    "bra", "bsr", "bt", "bf", "bt/s", "bf/s",
})
INDIRECT_CONTROL_MNEMONICS = frozenset({
    "braf", "bsrf", "jmp", "jsr", "rts", "rte",
})
DELAYED_CONTROL_MNEMONICS = frozenset({
    "bra", "bsr", "braf", "bsrf", "jmp", "jsr", "rts", "rte",
    "bt/s", "bf/s",
})
ALLOWED_REGISTERS = {"r0", "r1", "r2", "r3", "r4"}

# Renesas REJ09B0177 section 2.4.1 lists these mnemonics for the
# SH-2E core in the SH7058S. Keeping the injected source inside this explicit
# subset prevents the SH-2A Ghidra assembler profile from admitting a newer
# instruction that the target silicon cannot execute.
SH7058S_SH2E_MNEMONICS = frozenset({
    "add",
    "and",
    "bf",
    "bra",
    "bsr",
    "bt",
    "cmp/eq",
    "cmp/ge",
    "cmp/gt",
    "cmp/hi",
    "cmp/hs",
    "cmp/pl",
    "cmp/pz",
    "dt",
    "exts.b",
    "extu.b",
    "extu.w",
    "jmp",
    "jsr",
    "ldc",
    "lds.l",
    "mov",
    "mov.b",
    "mov.l",
    "mov.w",
    "muls.w",
    "mulu.w",
    "neg",
    "nop",
    "not",
    "or",
    "rte",
    "rts",
    "shar",
    "shll",
    "shll2",
    "shll8",
    "shll16",
    "shlr",
    "shlr2",
    "shlr8",
    "shlr16",
    "stc",
    "sts.l",
    "sts",
    "sub",
    "tst",
    "xor",
})


@dataclass(frozen=True)
class SourceStatement:
    line_number: int
    address: int
    kind: str
    text: str
    size: int


@dataclass(frozen=True)
class ParsedSource:
    path: Path
    labels: dict[str, int]
    statements: tuple[SourceStatement, ...]

    @property
    def instruction_count(self):
        return sum(item.kind == "instruction" for item in self.statements)

    @property
    def data_bytes(self):
        return sum(
            item.size
            for item in self.statements
            if item.kind != "instruction"
        )

    @property
    def statement_by_address(self):
        return {item.address: item for item in self.statements}


@dataclass(frozen=True)
class InstructionAudit:
    instructions: int
    delayed_transfers: int
    pc_relative_references: int
    direct_branches: int
    indirect_transfers: int


def _strip_comment(line):
    indexes = [
        index
        for marker in ("//", ";")
        if (index := line.find(marker)) >= 0
    ]
    return line[: min(indexes)] if indexes else line


def _number(text):
    value = text.strip().replace("_", "")
    if value.lower().startswith("0x"):
        return int(value, 16)
    return int(value, 10)


def _header_symbols(name, path, line_number):
    """Return the integer symbols of one included header."""
    facade = sys.modules.get("patches.map_switching_assembly")
    include_dir = INCLUDE_DIR if facade is None else facade.INCLUDE_DIR
    try:
        header = (include_dir / name).read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(
            f"{path}:{line_number}: cannot read the included {name}"
        ) from error
    symbols = {}
    for header_line, raw_line in enumerate(header.splitlines(), 1):
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        match = DEFINE_RE.fullmatch(line)
        if match is None:
            raise ValueError(
                f"{name}:{header_line}: an included header holds only "
                "comments and #define lines"
            )
        try:
            symbols[match["name"]] = _number(match["value"])
        except ValueError:
            continue
    return symbols


def _eval_expr(expr, symbols, path="<source>", line_number=0):
    """Safely evaluate a constant integer expression over ``symbols``."""
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as error:
        raise ValueError(
            f"{path}:{line_number}: invalid constant expression {expr!r}"
        ) from error

    def _visit(node):
        if isinstance(node, ast.Expression):
            return _visit(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            return int(node.value)
        if isinstance(node, ast.Name):
            if node.id not in symbols:
                raise ValueError(
                    f"{path}:{line_number}: undefined assembly symbol {node.id!r}"
                )
            return int(symbols[node.id])
        if isinstance(node, ast.UnaryOp):
            val = _visit(node.operand)
            if isinstance(node.op, ast.UAdd):
                return +val
            if isinstance(node.op, ast.USub):
                return -val
            if isinstance(node.op, ast.Invert):
                return ~val
        if isinstance(node, ast.BinOp):
            left = _visit(node.left)
            right = _visit(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.BitAnd):
                return left & right
            if isinstance(node.op, ast.BitOr):
                return left | right
            if isinstance(node.op, ast.BitXor):
                return left ^ right
            if isinstance(node.op, ast.LShift):
                return left << right
            if isinstance(node.op, ast.RShift):
                return left >> right
        raise ValueError(
            f"{path}:{line_number}: unsupported expression node in {expr!r}"
        )

    return _visit(tree)


def _format_hex(value, *, width=None):
    if value < 0:
        return f"-0x{-value:X}"
    if width is not None:
        return f"0x{value:0{width}X}"
    if value > 0xFFFF:
        return f"0x{value:08X}"
    return f"0x{value:X}"


def _substitute_symbols_in_line(raw_line, symbols, path, line_number):
    """Expand symbolic expressions in one active assembly statement."""
    code = _strip_comment(raw_line)
    comment = raw_line[len(code):]
    stripped = code.strip()
    if not stripped or not symbols:
        return raw_line
    expr_match = DIRECTIVE_EXPR_RE.fullmatch(stripped)
    if expr_match is not None:
        prefix = expr_match.group("prefix")
        body = expr_match.group("body")
        lower_prefix = prefix.strip().lower()
        width = 8 if lower_prefix in (".org", ".long", "bra", "bsr") else None
        parts = [part.strip() for part in body.split(",")]
        rendered_parts = []
        changed = False
        for part in parts:
            if any(tok in symbols for tok in SYMBOL_RE.findall(part)):
                rendered_parts.append(
                    _format_hex(
                        _eval_expr(part, symbols, path, line_number),
                        width=width,
                    )
                )
                changed = True
            else:
                rendered_parts.append(part)
        if changed:
            leading = code[: len(code) - len(code.lstrip())]
            return leading + prefix + ", ".join(rendered_parts) + comment
    replaced = SYMBOL_RE.sub(
        lambda item: (
            _format_hex(symbols[item[0]]) if item[0] in symbols else item[0]
        ),
        code,
    )
    return replaced + comment


def expand_c_includes(source, path="<source>"):
    """Expand only C ``.include "*.h"`` ``#define`` headers, keeping ``.equ``/``.if`` intact."""
    symbols = {}
    lines = []
    for line_number, raw_line in enumerate(source.splitlines(), 1):
        match = INCLUDE_RE.fullmatch(_strip_comment(raw_line).strip())
        if match:
            symbols.update(
                _header_symbols(match["name"], path, line_number)
            )
            lines.append("")
            continue
        if symbols:
            code = _strip_comment(raw_line)
            comment = raw_line[len(code):]
            code = SYMBOL_RE.sub(
                lambda item: (
                    _format_hex(symbols[item[0]])
                    if item[0] in symbols
                    else item[0]
                ),
                code,
            )
            raw_line = code + comment
        lines.append(raw_line)
    return "\n".join(lines) + "\n"


def expand_includes(source, path="<source>", *, symbols=None):
    """Expand ``.include "*.h"``, ``.equ``, ``.if``/``.else``/``.endif``, and symbols.

    Directives and inactive conditional lines become empty lines so every
    statement preserves its original line number.
    """
    active_symbols = {} if symbols is None else dict(symbols)
    cond_stack = []
    lines = []
    for line_number, raw_line in enumerate(source.splitlines(), 1):
        stripped = _strip_comment(raw_line).strip()
        if_match = IF_RE.fullmatch(stripped)
        if if_match:
            parent_active = all(item[1] for item in cond_stack)
            branch_val = (
                bool(_eval_expr(if_match["expr"], active_symbols, path, line_number))
                if parent_active
                else False
            )
            cond_stack.append([parent_active, branch_val, False])
            lines.append("")
            continue
        if stripped == ".else":
            if not cond_stack:
                raise ValueError(f"{path}:{line_number}: .else without .if")
            parent_active, branch_val, seen_else = cond_stack[-1]
            if seen_else:
                raise ValueError(f"{path}:{line_number}: duplicate .else in .if block")
            cond_stack[-1] = [parent_active, parent_active and (not branch_val), True]
            lines.append("")
            continue
        if stripped == ".endif":
            if not cond_stack:
                raise ValueError(f"{path}:{line_number}: .endif without .if")
            cond_stack.pop()
            lines.append("")
            continue
        if cond_stack and not all(item[1] for item in cond_stack):
            lines.append("")
            continue
        inc_match = INCLUDE_RE.fullmatch(stripped)
        if inc_match:
            active_symbols.update(
                _header_symbols(inc_match["name"], path, line_number)
            )
            lines.append("")
            continue
        equ_match = EQU_RE.fullmatch(stripped)
        if equ_match:
            active_symbols[equ_match["name"]] = _eval_expr(
                equ_match["expr"], active_symbols, path, line_number
            )
            lines.append("")
            continue
        lines.append(
            _substitute_symbols_in_line(raw_line, active_symbols, path, line_number)
        )
    if cond_stack:
        raise ValueError(f"{path}: unclosed .if block")
    return "\n".join(lines) + "\n"


def _values(text, path, line_number):
    values = [value.strip() for value in text.split(",")]
    if not values or any(not value for value in values):
        raise ValueError(f"{path}:{line_number}: invalid data directive")
    return values


def parse_source_text(source, path, start, end, *, symbols=None):
    """Parse the deliberately small SH-2E source subset this module accepts."""
    path = Path(path)
    labels = {}
    statements = []
    cursor = start
    for line_number, raw_line in enumerate(
        expand_includes(source, path, symbols=symbols).splitlines(), 1
    ):
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        match = LABEL_RE.fullmatch(line)
        if match:
            label = match.group(1)
            if label in labels:
                raise ValueError(f"{path}:{line_number}: duplicate {label}")
            labels[label] = cursor
            continue
        if line.startswith(".org "):
            address = _number(line[5:])
            if address < cursor:
                raise ValueError(
                    f"{path}:{line_number}: .org moves backward"
                )
            cursor = address
            if not start <= cursor <= end:
                raise ValueError(
                    f"{path}:{line_number}: .org is outside assembly unit"
                )
            continue
        if line.startswith(".align "):
            alignment = _number(line[7:])
            if alignment <= 0 or alignment & (alignment - 1):
                raise ValueError(
                    f"{path}:{line_number}: invalid .align"
                )
            cursor = (cursor + alignment - 1) & -alignment
            if cursor > end:
                raise ValueError(
                    f"{path}:{line_number}: alignment exceeds assembly unit"
                )
            continue

        directive = next(
            (
                (prefix, kind, width)
                for prefix, kind, width in (
                    (".byte ", "byte", 1),
                    (".word ", "word", 2),
                    (".long ", "long", 4),
                )
                if line.startswith(prefix)
            ),
            None,
        )
        if directive:
            prefix, kind, width = directive
            text = line[len(prefix) :].strip()
            size = width * len(_values(text, path, line_number))
        elif line.startswith("."):
            raise ValueError(
                f"{path}:{line_number}: unsupported directive"
            )
        else:
            kind = "instruction"
            text = line
            size = 2
            if cursor & 1:
                raise ValueError(
                    f"{path}:{line_number}: unaligned instruction"
                )
        if not start <= cursor or cursor + size > end:
            raise ValueError(
                f"{path}:{line_number}: statement is outside assembly unit"
            )
        statements.append(
            SourceStatement(line_number, cursor, kind, text, size)
        )
        cursor += size
    return ParsedSource(path, labels, tuple(statements))


def parse_source(path, start, end, *, symbols=None, rom="JK08A"):
    """Parse one tracked assembly source file."""
    path = Path(path)
    if symbols is None:
        from patches import target_symbols
        symbols = target_symbols.symbols_for_rom(rom)
    return parse_source_text(
        path.read_text(encoding="utf-8"), path, start, end, symbols=symbols
    )


def _labeled_literals(parsed, kind):
    statement_by_address = parsed.statement_by_address
    literals = {}
    for label, address in parsed.labels.items():
        statement = statement_by_address.get(address)
        if statement is None or statement.kind != kind:
            continue
        values = _values(
            statement.text, parsed.path, statement.line_number
        )
        if len(values) != 1:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: labeled .{kind} "
                "must contain one value"
            )
        literals[label] = _number(values[0])
    return literals


def _long_literals(parsed):
    return _labeled_literals(parsed, "long")


def _word_literals(parsed):
    return _labeled_literals(parsed, "word")


def _instruction_texts(parsed):
    return [
        item.text.lower()
        for item in parsed.statements
        if item.kind == "instruction"
    ]


def _validate_sh7058s_instruction_subset(parsed):
    for statement in parsed.statements:
        if statement.kind != "instruction":
            continue
        mnemonic = statement.text.split(None, 1)[0].lower()
        if mnemonic not in SH7058S_SH2E_MNEMONICS:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: instruction "
                f"{mnemonic} is outside the audited SH7058S SH-2E subset"
            )
