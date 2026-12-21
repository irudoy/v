"""Git, jq, and inline Python operation inspection for `tools/kb/hook.py`."""

from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from _hook_search import git_grep_operands
from _hook_shell import (
    GuardProtocol,
    _expanduser_str,
    call_name,
    candidates,
    option_files,
    shell_value,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

# Options of jq that take the next words as their values: data values, and a
# variable name followed by a file that jq reads.
JQ_DATA = {"--arg": 2, "--argjson": 2, "--indent": 1}
JQ_FILES = {"--slurpfile", "--rawfile", "--argfile"}
# Program text that loads jq modules or their metadata from the search path.
JQ_MODULES = re.compile(r"(?<![.\w$])(?:import|include)\b|\bmodulemeta\b")

_GIT_VALUED_FLAGS = {"-C", "-c", "--git-dir", "--work-tree"}
_PY_ALLOWED_IMPORTS = {
    "pathlib",
    "json",
    "tomllib",
    "hashlib",
    "datetime",
    "re",
    "sys",
    "os",
    "csv",
}
_PY_DATA_MODULES = {"json", "tomllib", "hashlib", "datetime", "re"}
_PY_DATA_METHODS = {
    "split",
    "rsplit",
    "strip",
    "partition",
    "replace",
    "decode",
    "encode",
    "get",
}
_PY_READERS = {
    "read_text",
    "read_bytes",
    "read",
    "readline",
    "readlines",
    "glob",
    "rglob",
    "iterdir",
}
_PY_WRITERS = {
    "write_text",
    "write_bytes",
    "write",
    "unlink",
    "rename",
    "replace",
    "touch",
    "mkdir",
}
_PY_SAFE_CALLS = {
    "print",
    "str",
    "bytes",
    "len",
    "any",
    "all",
    "sorted",
    "list",
    "dict",
    "tuple",
    "set",
    "SystemExit",
    "ValueError",
    "RuntimeError",
    "AssertionError",
    "enumerate",
    "range",
    "zip",
    "int",
    "bool",
    "isinstance",
    "split",
    "rsplit",
    "strip",
    "lstrip",
    "rstrip",
    "startswith",
    "endswith",
    "partition",
    "rpartition",
    "replace",
    "load",
    "loads",
    "dumps",
    "dump",
    "sha256",
    "hexdigest",
    "encode",
    "decode",
    "join",
    "get",
    "items",
    "keys",
    "values",
    "append",
    "now",
    "isoformat",
    # csv reads and writes only the file objects that open() checks.
    "reader",
    "writer",
    "DictReader",
    "DictWriter",
    "writerow",
    "writerows",
}


@dataclass(frozen=True, slots=True)
class _PythonContext:
    assignments: list[tuple[str, ast.expr]]
    stores: Counter[str]
    bindings: dict[str, ast.expr]
    imports: set[str]
    protected: bool


@dataclass
class _JqState:
    program: str | None = None
    files: list[str] = field(default_factory=list)
    strings: bool = False
    from_file: bool = False
    done: bool = False


def _git_command_parts(words: Sequence[str], cwd: Path) -> tuple[Path, str, list[str]] | None:
    index = 0
    while index < len(words) and words[index].startswith("-"):
        if words[index] == "-C" and index + 1 < len(words):
            cwd = cwd / words[index + 1]
        index += 2 if words[index] in _GIT_VALUED_FLAGS else 1
    if index >= len(words):
        return None
    return cwd, words[index], list(words[index + 1 :])


def _step_jq_option(word: str, words: Sequence[str], index: int, state: _JqState) -> int | str:
    if word == "--":
        state.done = True
        return index
    if word in JQ_DATA:
        return index + JQ_DATA[word]
    if word in JQ_FILES:
        state.files.extend(words[index + 1 : index + 2])
        return index + 2
    if word in {"--args", "--jsonargs"}:
        state.strings = True
    elif word == "--from-file" or (not word.startswith("--") and "f" in word):
        state.from_file = True
    elif word == "--library-path" or (not word.startswith("--") and "L" in word):
        return "cannot inspect jq module loading; use jq without -L, import, or include."
    return index


def _parse_jq_words(words: Sequence[str]) -> tuple[str | None, list[str], bool] | str:
    state = _JqState()
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if state.done or not word.startswith("-") or word == "-":
            if state.program is None:
                state.program = word
            elif not state.strings:
                state.files.append(word)
        else:
            stepped = _step_jq_option(word, words, index, state)
            if isinstance(stepped, str):
                return stepped
            index = stepped
    return state.program, state.files, state.from_file


def _collect_python_bindings(
    tree: ast.AST,
) -> tuple[list[tuple[str, ast.expr]], Counter[str], dict[str, ast.expr], set[str]]:
    assignments: list[tuple[str, ast.expr]] = []
    stores: Counter[str] = Counter()
    imports: set[str] = set()
    for item in ast.walk(tree):
        if (
            isinstance(item, ast.Assign)
            and len(item.targets) == 1
            and isinstance(item.targets[0], ast.Name)
        ):
            assignments.append((item.targets[0].id, item.value))
        elif isinstance(item, ast.withitem) and isinstance(item.optional_vars, ast.Name):
            assignments.append((item.optional_vars.id, item.context_expr))
        _record_python_store(item, stores, imports)
    bindings = {name: value for name, value in assignments if stores[name] == 1}
    return assignments, stores, bindings, imports


def _record_python_store(item: ast.AST, stores: Counter[str], imports: set[str]) -> None:
    if isinstance(item, ast.Name) and not isinstance(item.ctx, ast.Load):
        stores[item.id] += 1
    elif isinstance(item, ast.alias):
        stores[item.asname or item.name.split(".")[0]] += 1
    elif isinstance(item, (ast.Import, ast.ImportFrom)):
        for alias in item.names:
            imports.add(alias.asname or alias.name.split(".")[0])
    elif isinstance(item, (ast.Global, ast.Nonlocal)):
        stores.update(item.names)
    elif isinstance(item, ast.arg):
        stores[item.arg] += 1
    elif isinstance(item, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        if item.name is not None:
            stores[item.name] += 1
    elif isinstance(item, ast.MatchMapping) and item.rest is not None:
        stores[item.rest] += 1


def _resolve_call_path(
    node: ast.Call, bindings: dict[str, ast.expr], visited: tuple[str, ...]
) -> str | None:
    if not node.args:
        return None
    tail = call_name(node.func).split(".")[-1]
    if tail == "open":
        return _resolve_python_path(node.args[0], bindings, visited)
    if tail == "Path":
        parts = [_resolve_python_path(arg, bindings, visited) for arg in node.args]
        if any(part is None for part in parts):
            return None
        return str(Path(*(part for part in parts if part is not None)))
    return None


def _resolve_python_path(
    node: ast.AST, bindings: dict[str, ast.expr], visited: tuple[str, ...] = ()
) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in bindings and node.id not in visited:
        return _resolve_python_path(bindings[node.id], bindings, (*visited, node.id))
    if isinstance(node, ast.Call):
        return _resolve_call_path(node, bindings, visited)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        left = _resolve_python_path(node.left, bindings, visited)
        right = _resolve_python_path(node.right, bindings, visited)
        if left is not None and right is not None:
            return str(Path(left) / right) if isinstance(node.op, ast.Div) else left + right
    return None


def _check_protected_node(node: ast.AST) -> str | None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return (
            "cannot inspect custom Python operations on protected references; use the KB command."
        )
    if isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Attribute) for target in node.targets
    ):
        return (
            "cannot inspect rebound Python operations on protected references; use the KB command."
        )
    # A namespace such as `sys.modules[...].__dict__` rebinds a name without a binding form.
    if (
        isinstance(node, ast.Attribute) and (node.attr.startswith("__") or node.attr == "modules")
    ) or (isinstance(node, ast.Name) and node.id.startswith("__")):
        return "cannot inspect Python namespace access on protected references; use the KB command."
    if isinstance(node, ast.Import) and any(
        alias.name.split(".")[0] not in _PY_ALLOWED_IMPORTS for alias in node.names
    ):
        return (
            "cannot inspect external Python operations on protected references; use the KB command."
        )
    if (
        isinstance(node, ast.ImportFrom)
        and (node.module or "").split(".")[0] not in _PY_ALLOWED_IMPORTS
    ):
        return (
            "cannot inspect external Python operations on protected references; use the KB command."
        )
    return None


def _check_protected_python_ast(tree: ast.AST) -> str | None:
    for node in ast.walk(tree):
        reason = _check_protected_node(node)
        if reason is not None:
            return reason
    return None


def _is_python_data_call(node: ast.Call, ctx: _PythonContext, visited: tuple[int, ...]) -> bool:
    if isinstance(node.func, ast.Attribute):
        name = call_name(node.func)
        if name.split(".")[0] in _PY_DATA_MODULES:
            return True
        if (
            node.func.attr == "read_text"
            and _resolve_python_path(node.func.value, ctx.bindings) is not None
        ):
            return True
        return _is_python_data(node.func.value, ctx, visited) and node.func.attr in _PY_DATA_METHODS
    if isinstance(node.func, ast.Name) and node.func.id in {"str", "bytes", "repr"}:
        return node.func.id not in ctx.bindings and node.func.id not in ctx.imports
    return False


def _is_python_name_data(node: ast.Name, ctx: _PythonContext, visited: tuple[int, ...]) -> bool:
    # Repeated literal-data transformations are finite too. Every preceding
    # assignment must be data; file operands still use the unique-binding
    # resolver above. A name that another form also binds is not data.
    if sum(name == node.id for name, _ in ctx.assignments) != ctx.stores[node.id]:
        return False
    values = [
        value
        for name, value in ctx.assignments
        if name == node.id and (value.lineno, value.col_offset) < (node.lineno, node.col_offset)
    ]
    return bool(values) and all(
        id(value) not in visited and _is_python_data(value, ctx, (*visited, id(value)))
        for value in values
    )


def _is_python_data(node: ast.AST, ctx: _PythonContext, visited: tuple[int, ...] = ()) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_python_data(item, ctx, visited) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(_is_python_data(item, ctx, visited) for item in node.values)
    if isinstance(node, ast.Subscript):
        return _is_python_data(node.value, ctx, visited)
    if isinstance(node, ast.Name):
        return _is_python_name_data(node, ctx, visited)
    return isinstance(node, ast.Call) and _is_python_data_call(node, ctx, visited)


def _open_call_operand(call: ast.Call, ctx: _PythonContext) -> tuple[str | None, str, str | None]:
    if isinstance(call.func, ast.Attribute):
        value = _resolve_python_path(call.func.value, ctx.bindings)
        position = 0
    else:
        value = _resolve_python_path(call.args[0], ctx.bindings) if call.args else None
        position = 1
    flags = next(
        (
            _resolve_python_path(item.value, ctx.bindings)
            for item in call.keywords
            if item.arg == "mode"
        ),
        _resolve_python_path(call.args[position], ctx.bindings)
        if len(call.args) > position
        else "r",
    )
    if flags is None and ctx.protected:
        return None, "read", "cannot inspect dynamic Python file mode; use an explicit mode."
    mode = "edit" if any(flag in (flags or "") for flag in "wax+") else "read"
    return value, mode, None


def _io_method_operand(
    call: ast.Call, name: str, ctx: _PythonContext
) -> tuple[bool, str | None, str, str | None, str | None]:
    if not isinstance(call.func, ast.Attribute):
        return False, None, "read", None, None
    operand = call.func.value
    value = _resolve_python_path(operand, ctx.bindings)
    mode = "edit" if name in _PY_WRITERS else "read"
    # String replacement is data, unlike Path.replace(), which takes one argument, and os.replace().
    module = isinstance(operand, ast.Name) and operand.id in ctx.imports
    if name == "replace" and (
        _is_python_data(operand, ctx) or (len(call.args) >= 2 and not module)
    ):
        return False, None, mode, None, None
    destination: str | None = None
    if name in {"rename", "replace"} and call.args:
        destination = _resolve_python_path(call.args[0], ctx.bindings)
        if destination is None and ctx.protected:
            return (
                True,
                value,
                mode,
                None,
                "cannot inspect a dynamic Python destination; use an explicit path.",
            )
    return True, value, mode, destination, None


def _git_show_check(guard: GuardProtocol, args: list[str], cwd: Path) -> str | None:
    revisions = args[: args.index("--")] if "--" in args else args
    for word in revisions:
        if ":" in word and not word.startswith("-"):
            reason = guard.shell_paths([word.split(":", 1)[1]], "read", cwd)
            if reason is not None:
                return reason
    return None


def _git_grep_check(guard: GuardProtocol, args: list[str], cwd: Path) -> str | None:
    try:
        files, scopes = git_grep_operands(args)
    except ValueError as error:
        return f"cannot inspect git grep operands: {error}; use literal supported arguments."
    return guard.shell_paths(files, "read", cwd) or guard.search_scopes(scopes, cwd)


def _git_subcommand_check(
    guard: GuardProtocol, command: str, args: list[str], cwd: Path
) -> tuple[bool, str | None]:
    if command == "commit":
        return True, guard.shell_paths(
            option_files(args, {"-F", "--file", "-t", "--template"}), "read", cwd
        )
    if command == "show":
        reason = _git_show_check(guard, args, cwd)
        return (True, reason) if reason is not None else (False, None)
    if command in {"restore", "checkout", "rm", "mv"}:
        staged_only = ("--staged" in args and "--worktree" not in args) or "--cached" in args
        return True, (
            None
            if staged_only
            else guard.shell_paths([word for word in args if not word.startswith("-")], "edit", cwd)
        )
    if command == "grep":
        return True, _git_grep_check(guard, args, cwd)
    if command == "diff" and "--no-index" in args:
        return True, guard.shell_paths(
            [word for word in args if not word.startswith("-")], "read", cwd
        )
    return False, None


def _check_jq_file_program(
    guard: GuardProtocol, program: str, variables: dict[str, str], cwd: Path
) -> str | None:
    # A program file may load modules too; its text is inspected.
    source = shell_value(program, variables)
    reason = guard.shell_paths([source], "read", cwd)
    if reason is not None:
        return reason
    try:
        text = (cwd / _expanduser_str(source)).read_text()
    except (OSError, UnicodeDecodeError):
        return "cannot read the jq program file; use a literal program or a readable file."
    if JQ_MODULES.search(text):
        return "cannot inspect jq module loading; use jq without -L, import, or include."
    return None


def _check_jq_program(
    guard: GuardProtocol,
    program: str | None,
    *,
    from_file: bool,
    variables: dict[str, str],
    cwd: Path,
) -> str | None:
    if program is None:
        return None
    if from_file:
        return _check_jq_file_program(guard, program, variables, cwd)
    if getattr(program, "parameter", False):
        return "cannot inspect a jq program that a shell expansion supplies; use a literal program."
    if JQ_MODULES.search(program):
        return "cannot inspect jq module loading; use jq without -L, import, or include."
    return None


def _python_call_targets(
    call: ast.Call, name: str, ctx: _PythonContext
) -> tuple[bool, str | None, str, str | None, str | None]:
    if name == "Path":
        return (
            True,
            (_resolve_python_path(call, ctx.bindings) if call.args else None),
            "read",
            None,
            None,
        )
    if name == "open":
        value, mode, error = _open_call_operand(call, ctx)
        return True, value, mode, None, error
    if isinstance(call.func, ast.Attribute) and name in _PY_READERS | _PY_WRITERS:
        return _io_method_operand(call, name, ctx)
    if ctx.protected and name not in _PY_SAFE_CALLS:
        return (
            True,
            None,
            "read",
            None,
            (
                "cannot inspect an unknown Python operation on protected references; "
                "use the KB command."
            ),
        )
    return False, None, "read", None, None


def _inspect_python_call(
    guard: GuardProtocol, call: ast.Call, ctx: _PythonContext, cwd: Path
) -> str | None:
    name = call_name(call.func).split(".")[-1]
    if (
        ctx.protected
        and isinstance(call.func, ast.Name)
        and name in _PY_SAFE_CALLS
        and ctx.stores[name]
    ):
        return (
            "cannot inspect a rebound Python operation on protected references; use the KB command."
        )
    active, value, mode, destination, error = _python_call_targets(call, name, ctx)
    if error is not None:
        return error
    if not active:
        return None
    if destination is not None:
        dest_reason = guard.shell_paths([destination], "edit", cwd)
        if dest_reason is not None:
            return dest_reason
    if value is None:
        # A dynamic operand may reach a guarded file through a link or a
        # rebound namespace, so it is not inspected.
        return (
            "cannot inspect a dynamic Python file operand; use the KB command."
            if ctx.protected
            else None
        )
    return guard.shell_paths([value], mode, cwd)


class _GuardLangMixin:
    def git_operation(self: GuardProtocol, words: Sequence[str], cwd: Path) -> str | None:
        parts = _git_command_parts(words, cwd)
        if parts is None:
            return None
        cwd, command, args = parts
        reason = self.shell_paths(option_files(args, {"--output"}), "edit", cwd)
        if reason is not None:
            return reason
        handled, sub_reason = _git_subcommand_check(self, command, args, cwd)
        if handled:
            return sub_reason
        if self.git_passes(words):
            return None
        return self.shell_paths(
            [part for word in args for part in candidates(word)], "unknown", cwd
        )

    def jq_operation(
        self: GuardProtocol, words: Sequence[str], variables: dict[str, str], cwd: Path
    ) -> str | None:
        """Inspect the files that jq reads; its program text is data.

        The first operand is the program, or with `-f` the file that holds
        it, and the later operands are input files, or data after `--args`
        and `--jsonargs`. Module loading reads files that the program names,
        so it is denied, as is a program that a shell expansion supplies.
        """
        parsed = _parse_jq_words(words)
        if isinstance(parsed, str):
            return parsed
        program, files, from_file = parsed
        reason = _check_jq_program(self, program, from_file=from_file, variables=variables, cwd=cwd)
        if reason is not None:
            return reason
        return self.shell_paths([shell_value(word, variables) for word in files], "read", cwd)

    def python_operations(
        self: GuardProtocol, source: str, cwd: Path, extra_refs: Sequence[str] = ()
    ) -> str | None:
        """Inspect finite literal file forms; unknown uses of protected data refuse."""
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return "cannot inspect the Python program; use complete literal file operations."
        assignments, stores, bindings, imports = _collect_python_bindings(tree)
        protected = any(
            self.shell_paths(candidates(value), "unknown", cwd) is not None for value in extra_refs
        ) or any(
            self.shell_paths(candidates(node.value), "unknown", cwd) is not None
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
        if protected:
            reason = _check_protected_python_ast(tree)
            if reason is not None:
                return reason
        ctx = _PythonContext(
            assignments=assignments,
            stores=stores,
            bindings=bindings,
            imports=imports,
            protected=protected,
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                reason = _inspect_python_call(self, node, ctx, cwd)
                if reason is not None:
                    return reason
        return None
