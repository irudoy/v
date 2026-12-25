"""SH-2E assembly source preprocessing, parsing, and literal extraction helpers."""

from __future__ import annotations

import ast
import operator
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

LABEL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):$")
# `.include "<name>"` names a generated header in `INCLUDE_DIR`. Its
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
INCLUDE_DIR = Path(__file__).resolve().parents[1]
REGISTER_RE = re.compile(r"\b(?:r(?:1[0-5]|[0-9])|pr|gbr|sr|mach|macl)\b")
CONTROL_RE = re.compile(r"^(bra|bsr|bt|bf|jmp|jsr|rts)\b", re.IGNORECASE)
PC_RELATIVE_RE = re.compile(
    r"^(mov\.(?P<width>[wl])|mova)\s+"
    r"@\((?P<label>[A-Za-z_][A-Za-z0-9_]*),\s*pc\),"
    r"(?P<register>r(?:1[0-5]|[0-9]))$",
    re.IGNORECASE,
)
DIRECT_BRANCH_MNEMONICS = frozenset(
    {
        "bra",
        "bsr",
        "bt",
        "bf",
        "bt/s",
        "bf/s",
    }
)
INDIRECT_CONTROL_MNEMONICS = frozenset(
    {
        "braf",
        "bsrf",
        "jmp",
        "jsr",
        "rts",
        "rte",
    }
)
DELAYED_CONTROL_MNEMONICS = frozenset(
    {
        "bra",
        "bsr",
        "braf",
        "bsrf",
        "jmp",
        "jsr",
        "rts",
        "rte",
        "bt/s",
        "bf/s",
    }
)
ALLOWED_REGISTERS = {"r0", "r1", "r2", "r3", "r4"}

# Renesas REJ09B0177 section 2.4.1 lists these mnemonics for the
# SH-2E core in the SH7058S. Keeping the injected source inside this explicit
# subset prevents the SH-2A Ghidra assembler profile from admitting a newer
# instruction that the target silicon cannot execute.
SH7058S_SH2E_MNEMONICS = frozenset(
    {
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
    }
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
    def instruction_count(self) -> int:
        return sum(item.kind == "instruction" for item in self.statements)

    @property
    def data_bytes(self) -> int:
        return sum(item.size for item in self.statements if item.kind != "instruction")

    @property
    def statement_by_address(self) -> dict[int, SourceStatement]:
        return {item.address: item for item in self.statements}


@dataclass(frozen=True)
class InstructionAudit:
    instructions: int
    delayed_transfers: int
    pc_relative_references: int
    direct_branches: int
    indirect_transfers: int


def _strip_comment(line: str) -> str:
    indexes = [index for marker in ("//", ";") if (index := line.find(marker)) >= 0]
    return line[: min(indexes)] if indexes else line


def _number(text: str) -> int:
    value = text.strip().replace("_", "")
    if value.lower().startswith("0x"):
        return int(value, 16)
    return int(value, 10)


def _active_include_dir() -> Path:
    for mod_name in ("patches.core.assembly", "patches.core"):
        facade = sys.modules.get(mod_name)
        if facade is not None and hasattr(facade, "INCLUDE_DIR"):
            candidate = Path(facade.INCLUDE_DIR)
            if candidate != INCLUDE_DIR:
                return candidate
    return INCLUDE_DIR


def _resolve_header_path(name: str, path: str | Path) -> Path | None:
    include_dir = _active_include_dir()
    direct = include_dir / name
    if direct.is_file():
        return direct
    source_parent = Path(path).parent
    if source_parent != Path() and (source_parent / name).is_file():
        return source_parent / name
    if include_dir == INCLUDE_DIR:
        matches = sorted(
            candidate for candidate in include_dir.glob(f"*/{name}") if candidate.is_file()
        )
        if len(matches) == 1:
            return matches[0]
    return None


def _header_symbols(name: str, path: str | Path, line_number: int) -> dict[str, int]:
    """Return the integer symbols of one included header."""
    header_path = _resolve_header_path(name, path)
    if header_path is None:
        raise ValueError(f"{path}:{line_number}: cannot read the included {name}")
    try:
        header = header_path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"{path}:{line_number}: cannot read the included {name}") from error
    symbols: dict[str, int] = {}
    for header_line, raw_line in enumerate(header.splitlines(), 1):
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        match = DEFINE_RE.fullmatch(line)
        if match is None:
            raise ValueError(
                f"{name}:{header_line}: an included header holds only comments and #define lines"
            )
        try:
            symbols[match["name"]] = _number(match["value"])
        except ValueError:
            continue
    return symbols


def _eval_node(
    node: ast.AST,
    symbols: Mapping[str, int],
    expr: str,
    path: str | Path,
    line_number: int,
) -> int:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, symbols, expr, path, line_number)
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
    ):
        return int(node.value)
    if isinstance(node, ast.Name):
        if node.id not in symbols:
            raise ValueError(f"{path}:{line_number}: undefined assembly symbol {node.id!r}")
        return int(symbols[node.id])
    if isinstance(node, ast.UnaryOp):
        unary_fn = _UNARY_OPS.get(type(node.op))
        if unary_fn is not None:
            return unary_fn(_eval_node(node.operand, symbols, expr, path, line_number))
    if isinstance(node, ast.BinOp):
        binary_fn = _BINARY_OPS.get(type(node.op))
        if binary_fn is not None:
            return binary_fn(
                _eval_node(node.left, symbols, expr, path, line_number),
                _eval_node(node.right, symbols, expr, path, line_number),
            )
    raise ValueError(f"{path}:{line_number}: unsupported expression node in {expr!r}")


def _eval_expr(
    expr: str,
    symbols: Mapping[str, int],
    path: str | Path = "<source>",
    line_number: int = 0,
) -> int:
    """Safely evaluate a constant integer expression over ``symbols``."""
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as error:
        raise ValueError(f"{path}:{line_number}: invalid constant expression {expr!r}") from error
    return _eval_node(tree, symbols, expr, path, line_number)


def _format_hex(value: int, *, width: int | None = None) -> str:
    if value < 0:
        return f"-0x{-value:X}"
    if width is not None:
        return f"0x{value:0{width}X}"
    if value > 0xFFFF:
        return f"0x{value:08X}"
    return f"0x{value:X}"


def _substitute_symbols_in_line(
    raw_line: str,
    symbols: Mapping[str, int],
    path: str | Path,
    line_number: int,
) -> str:
    """Expand symbolic expressions in one active assembly statement."""
    code = _strip_comment(raw_line)
    comment = raw_line[len(code) :]
    stripped = code.strip()
    if not stripped or not symbols:
        return raw_line
    expr_match = DIRECTIVE_EXPR_RE.fullmatch(stripped)
    if expr_match is not None:
        prefix = str(expr_match.group("prefix"))
        body = str(expr_match.group("body"))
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
        lambda item: _format_hex(symbols[item[0]]) if item[0] in symbols else item[0],
        code,
    )
    return replaced + comment


def expand_c_includes(source: str, path: str | Path = "<source>") -> str:
    """Expand only C ``.include "*.h"`` ``#define`` headers, keeping ``.equ``/``.if`` intact."""
    symbols: dict[str, int] = {}
    lines: list[str] = []
    for line_number, raw_line in enumerate(source.splitlines(), 1):
        match = INCLUDE_RE.fullmatch(_strip_comment(raw_line).strip())
        if match:
            symbols.update(_header_symbols(match["name"], path, line_number))
            lines.append("")
            continue
        output_line = raw_line
        if symbols:
            code = _strip_comment(raw_line)
            comment = raw_line[len(code) :]
            code = SYMBOL_RE.sub(
                lambda item: _format_hex(symbols[item[0]]) if item[0] in symbols else item[0],
                code,
            )
            output_line = code + comment
        lines.append(output_line)
    return "\n".join(lines) + "\n"


def _step_conditional_directive(
    stripped: str,
    cond_stack: list[list[bool]],
    active_symbols: Mapping[str, int],
    path: str | Path,
    line_number: int,
) -> bool:
    if_match = IF_RE.fullmatch(stripped)
    if if_match:
        parent_active = all(item[1] for item in cond_stack)
        branch_val = (
            bool(_eval_expr(if_match["expr"], active_symbols, path, line_number))
            if parent_active
            else False
        )
        cond_stack.append([parent_active, branch_val, False])
        return True
    if stripped == ".else":
        if not cond_stack:
            raise ValueError(f"{path}:{line_number}: .else without .if")
        parent_active, branch_val, seen_else = cond_stack[-1]
        if seen_else:
            raise ValueError(f"{path}:{line_number}: duplicate .else in .if block")
        cond_stack[-1] = [parent_active, parent_active and (not branch_val), True]
        return True
    if stripped == ".endif":
        if not cond_stack:
            raise ValueError(f"{path}:{line_number}: .endif without .if")
        cond_stack.pop()
        return True
    return False


def expand_includes(
    source: str,
    path: str | Path = "<source>",
    *,
    symbols: Mapping[str, int] | None = None,
) -> str:
    """Expand ``.include "*.h"``, ``.equ``, ``.if``/``.else``/``.endif``, and symbols.

    Directives and inactive conditional lines become empty lines so every
    statement preserves its original line number.
    """
    active_symbols: dict[str, int] = {} if symbols is None else dict(symbols)
    cond_stack: list[list[bool]] = []
    lines: list[str] = []
    for line_number, raw_line in enumerate(source.splitlines(), 1):
        stripped = _strip_comment(raw_line).strip()
        if _step_conditional_directive(stripped, cond_stack, active_symbols, path, line_number):
            lines.append("")
            continue
        if cond_stack and not all(item[1] for item in cond_stack):
            lines.append("")
            continue
        inc_match = INCLUDE_RE.fullmatch(stripped)
        if inc_match:
            active_symbols.update(_header_symbols(inc_match["name"], path, line_number))
            lines.append("")
            continue
        equ_match = EQU_RE.fullmatch(stripped)
        if equ_match:
            active_symbols[equ_match["name"]] = _eval_expr(
                equ_match["expr"], active_symbols, path, line_number
            )
            lines.append("")
            continue
        lines.append(_substitute_symbols_in_line(raw_line, active_symbols, path, line_number))
    if cond_stack:
        raise ValueError(f"{path}: unclosed .if block")
    return "\n".join(lines) + "\n"


def _values(text: str, path: str | Path, line_number: int) -> list[str]:
    values = [value.strip() for value in text.split(",")]
    if not values or any(not value for value in values):
        raise ValueError(f"{path}:{line_number}: invalid data directive")
    return values


def _apply_cursor_directive(
    line: str,
    cursor: int,
    bounds: tuple[int, int],
    path: Path,
    line_number: int,
) -> int | None:
    start, end = bounds
    if line.startswith(".org "):
        address = _number(line[5:])
        if address < cursor:
            raise ValueError(f"{path}:{line_number}: .org moves backward")
        if not start <= address <= end:
            raise ValueError(f"{path}:{line_number}: .org is outside assembly unit")
        return address
    if line.startswith(".align "):
        alignment = _number(line[7:])
        if alignment <= 0 or alignment & (alignment - 1):
            raise ValueError(f"{path}:{line_number}: invalid .align")
        aligned = (cursor + alignment - 1) & -alignment
        if aligned > end:
            raise ValueError(f"{path}:{line_number}: alignment exceeds assembly unit")
        return aligned
    return None


def _parse_statement_body(
    line: str,
    cursor: int,
    path: Path,
    line_number: int,
) -> tuple[str, str, int]:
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
    if directive is not None:
        prefix, kind, width = directive
        text = line[len(prefix) :].strip()
        size = width * len(_values(text, path, line_number))
        return kind, text, size
    if line.startswith("."):
        raise ValueError(f"{path}:{line_number}: unsupported directive")
    if cursor & 1:
        raise ValueError(f"{path}:{line_number}: unaligned instruction")
    return "instruction", line, 2


def parse_source_text(
    source: str,
    path: str | Path,
    start: int,
    end: int,
    *,
    symbols: Mapping[str, int] | None = None,
) -> ParsedSource:
    """Parse the deliberately small SH-2E source subset this module accepts."""
    path = Path(path)
    labels: dict[str, int] = {}
    statements: list[SourceStatement] = []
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
        next_cursor = _apply_cursor_directive(line, cursor, (start, end), path, line_number)
        if next_cursor is not None:
            cursor = next_cursor
            continue
        kind, text, size = _parse_statement_body(line, cursor, path, line_number)
        if not start <= cursor or cursor + size > end:
            raise ValueError(f"{path}:{line_number}: statement is outside assembly unit")
        statements.append(SourceStatement(line_number, cursor, kind, text, size))
        cursor += size
    return ParsedSource(path, labels, tuple(statements))


def parse_source(
    path: str | Path,
    start: int,
    end: int,
    *,
    symbols: Mapping[str, int] | None = None,
) -> ParsedSource:
    """Parse one tracked assembly source file."""
    path = Path(path)
    return parse_source_text(path.read_text(encoding="utf-8"), path, start, end, symbols=symbols)


def _labeled_literals(parsed: ParsedSource, kind: str) -> dict[str, int]:
    statement_by_address = parsed.statement_by_address
    literals: dict[str, int] = {}
    for label, address in parsed.labels.items():
        statement = statement_by_address.get(address)
        if statement is None or statement.kind != kind:
            continue
        values = _values(statement.text, parsed.path, statement.line_number)
        if len(values) != 1:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: labeled .{kind} must contain one value"
            )
        literals[label] = _number(values[0])
    return literals


def _long_literals(parsed: ParsedSource) -> dict[str, int]:
    return _labeled_literals(parsed, "long")


def _word_literals(parsed: ParsedSource) -> dict[str, int]:
    return _labeled_literals(parsed, "word")


def _instruction_texts(parsed: ParsedSource) -> list[str]:
    return [item.text.lower() for item in parsed.statements if item.kind == "instruction"]


def _validate_sh7058s_instruction_subset(parsed: ParsedSource) -> None:
    for statement in parsed.statements:
        if statement.kind != "instruction":
            continue
        mnemonic = statement.text.split(None, 1)[0].lower()
        if mnemonic not in SH7058S_SH2E_MNEMONICS:
            raise ValueError(
                f"{parsed.path}:{statement.line_number}: instruction "
                f"{mnemonic} is outside the audited SH7058S SH-2E subset"
            )
