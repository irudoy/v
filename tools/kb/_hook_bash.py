"""Bash command inspection and scope checks for `tools/kb/hook.py`."""

from __future__ import annotations

import fnmatch
import glob
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from _hook_commands import filesystem_operations, link_targets, make_operands
from _hook_diagnostics import diagnostic_files
from _hook_search import SEARCHERS, editor_file_actions, editor_inputs, file_operands
from _hook_shell import (
    DYNAMIC,
    PATHLIKE,
    SEQUENCE,
    WRAPPERS,
    GuardProtocol,
    _assignment,
    _basename,
    _expanduser_str,
    _unwrap,
    _uv_run,
    _wrapped,
    api_files,
    candidates,
    commands,
    executed,
    expand,
    literal_loops,
    messaging_script,
    option_files,
    redirections,
    shell_value,
    split,
    xargs_command,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

RUNNERS = ("tools/", "patches/")
DIRECTORY = ("cd", "pushd", "popd")
INTERPRETER = re.compile(r"(?:python(?:\d+(?:\.\d+)?)?|bash|sh|zsh)$")
_GH_DATA_SUBCOMMANDS = frozenset({"create", "comment", "close", "edit", "reopen", "view"})
_GH_FILE_OPTIONS = {"--body-file", "-F", "--template", "-T", "--recover"}
_NOOP_BUILTINS = frozenset({"printf", "echo", "true", "false", ":", "exit", "return"})
_TEST_FILE_FLAGS = frozenset(
    {"-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-h", "-nt", "-ot", "-ef"}
)


def _strip_glob_prefix(path: str) -> str:
    first = next((index for index, char in enumerate(path) if char in "*?["), None)
    if first is None:
        return path
    prefix = path[:first]
    return prefix if prefix.endswith("/") else str(Path(prefix).parent)


def _python_inline_source(
    clean: list[str], documents: list[tuple[str, bool]]
) -> tuple[str, list[str]] | None:
    python_args = clean[1:]
    while (
        python_args and python_args[0].startswith("-") and python_args[0] not in {"-", "-c", "-m"}
    ):
        python_args = python_args[2:] if python_args[0] in {"-W", "-X"} else python_args[1:]
    stdin = bool(documents) and (not python_args or python_args[0] == "-")
    if "-c" not in clean and not stdin:
        return None
    if "-c" in clean:
        pos = clean.index("-c")
        return clean[pos + 1], clean[pos + 2 :]
    arguments = clean[clean.index("-") + 1 :] if "-" in clean else []
    return "\n".join(item[0] for item in documents), arguments


def _prepare_command(
    guard: GuardProtocol,
    words: list[str],
    variables: dict[str, str],
    inherited: dict[str, str],
    cwd: Path,
) -> tuple[str | None, dict[str, str], list[str], list[str]]:
    for word in words:
        reason = guard.substitutions(word, cwd)
        if reason is not None:
            return reason, variables, [], []
    local = variables.copy()
    prefix = list(words)
    wrapper_values: list[str] = []
    while prefix:
        if _assignment(prefix[0]):
            key, value = prefix.pop(0).split("=", 1)
            local[key] = shell_value(value, variables)
        elif (unwrapped := _wrapped(prefix)) is not None:
            prefix, values = unwrapped
            wrapper_values.extend(values)
        else:
            break
    # Wrapper option values such as `time -o FILE` and `env -C DIR` may name paths.
    reason = guard.shell_paths(
        [shell_value(value, variables) for value in wrapper_values], "unknown", cwd
    )
    if reason is not None:
        return reason, local, [], []
    extra_refs = [value for name, value in local.items() if inherited.get(name) != value]
    executables: list[str] = []
    leaf = executed(words, executables)
    for executable in executables:
        value = shell_value(executable, variables)
        if "/" in value:
            reason = guard.shell_paths([value], "read", cwd)
            if reason is not None:
                return reason, local, extra_refs, []
    return None, local, extra_refs, leaf


def _check_redirections_and_docs(
    guard: GuardProtocol,
    leaf: list[str],
    documents: list[tuple[str, bool]],
    variables: dict[str, str],
    cwd: Path,
) -> tuple[str | None, list[str]]:
    clean, redirects = redirections(leaf)
    for operator, value in redirects:
        if operator == "<<<":
            reason = guard.substitutions(value, cwd)
        else:
            reason = guard.shell_paths(
                [shell_value(value, variables)],
                "read" if operator in {"<", "<&"} else "edit",
                cwd,
            )
        if reason is not None:
            return reason, []
    if not clean:
        return None, []
    for text, quoted in documents:
        if not quoted:
            reason = guard.substitutions(text, cwd)
            if reason is not None:
                return reason, []
    return None, clean


def _check_python_command(
    guard: GuardProtocol,
    clean: list[str],
    documents: list[tuple[str, bool]],
    state: tuple[dict[str, str], list[str], Path],
) -> tuple[bool, str | None]:
    variables, extra_refs, cwd = state
    inline = _python_inline_source(clean, documents)
    if inline is not None:
        source, arguments = inline
        reason = guard.shell_paths(
            [part for word in arguments for part in candidates(shell_value(word, variables))],
            "unknown",
            cwd,
        )
        if reason is not None:
            return True, reason
        return True, guard.python_operations(source, cwd, extra_refs)
    if len(clean) > 1 and messaging_script(clean[1]):
        reason = guard.shell_paths(
            [part for value in extra_refs for part in candidates(value)], "unknown", cwd
        )
        if reason is not None:
            return True, reason
        values = option_files(clean[2:], {"--file"})
        return True, guard.shell_paths(
            [shell_value(value, variables) for value in values], "read", cwd
        )
    return False, None


def _check_xargs_command(
    guard: GuardProtocol, clean: list[str], variables: dict[str, str], cwd: Path
) -> str | None:
    try:
        invoked = xargs_command(clean[1:])
    except ValueError as error:
        return f"cannot inspect xargs: {error}; use explicit paths."
    if not invoked:
        return None
    if any(getattr(invoked[0], key, False) for key in ("parameter", "expansion")):
        return "cannot inspect a dynamic xargs command; use an explicit command."
    executable = shell_value(invoked[0], variables)
    if "/" in executable or re.search(r"[$`]", executable):
        reason = guard.shell_paths([executable], "read", cwd)
        if reason is not None:
            return reason
    direct = _basename(executable)
    if direct in WRAPPERS or direct == "uv" or INTERPRETER.match(direct):
        return "cannot inspect wrapped xargs execution; use a direct command."
    trusted = direct == "kb" or (
        direct not in {"git", *DIRECTORY}
        and "/" in executable
        and (guard.relative(executable, cwd) or "").startswith(RUNNERS)
    )
    return (
        "cannot bound filesystem operands supplied by xargs; use explicit paths."
        if direct not in {"printf", "echo", "true", "false", ":"} and not trusted
        else None
    )


def _check_gh_command(
    guard: GuardProtocol, clean: list[str], variables: dict[str, str], cwd: Path
) -> tuple[bool, str | None]:
    if len(clean) > 2 and clean[1] in {"issue", "pr"} and clean[2] in _GH_DATA_SUBCOMMANDS:
        # Numbers, URLs, branches, and text options are data; only file options read files.
        return True, guard.shell_paths(
            [shell_value(val, variables) for val in option_files(clean[3:], _GH_FILE_OPTIONS)],
            "read",
            cwd,
        )
    if clean[1:2] == ["api"]:
        # The endpoint and the field values are request data.
        return True, guard.shell_paths(
            api_files([shell_value(word, variables) for word in clean[2:]]), "read", cwd
        )
    return False, None


def _check_special_command(
    guard: GuardProtocol,
    program: str,
    clean: list[str],
    documents: list[tuple[str, bool]],
    state: tuple[dict[str, str], list[str], Path],
) -> tuple[bool, str | None]:
    variables, extra_refs, cwd = state
    if program == "git":
        return True, guard.git_operation([shell_value(word, variables) for word in clean[1:]], cwd)
    if program == "gh":
        return _check_gh_command(guard, clean, variables, cwd)
    if program == "for" and clean[2:3] == ["in"]:
        # A for-list holds data, and its variable stays unknown in the loop
        # body; only a pattern in it lists files.
        values = [shell_value(word, variables) for word in clean[3:]]
        return True, guard.shell_paths(
            [value for value in values if glob.has_magic(DYNAMIC.sub("", value))], "read", cwd
        )
    if INTERPRETER.match(program) and program.startswith("python"):
        return _check_python_command(guard, clean, documents, (variables, extra_refs, cwd))
    if program == "xargs":
        return True, _check_xargs_command(guard, clean, variables, cwd)
    return False, None


def _check_editor_command(
    guard: GuardProtocol, program: str, clean: list[str], variables: dict[str, str], cwd: Path
) -> str | None:
    try:
        mode, files, sources = editor_inputs(clean)
    except ValueError as error:
        return f"cannot inspect editor operands: {error}; use supported literal options."
    reason = guard.shell_paths([shell_value(value, variables) for value in files], mode, cwd)
    if reason is not None:
        return reason
    return guard.shell_paths(
        [
            part
            for source in sources
            if editor_file_actions(source, program)
            for part in PATHLIKE.findall(shell_value(source, variables))
        ],
        "unknown",
        cwd,
    )


def _apply_filesystem_operations(
    guard: GuardProtocol, operations: list[tuple[str, Any]], cwd: Path
) -> str | None:
    for mode, values in operations:
        if mode == "edit_scope":
            reason = guard.edit_scopes(values, cwd)
        elif mode == "copy_dir":
            reason = guard.copy_directory_targets(values, cwd)
        else:
            # Preserve ShellWord instances (with brace/wildcard metadata) in values.
            reason = guard.shell_paths(values, mode, cwd)
        if reason is not None:
            return reason
    return None


def _check_diagnostic_and_fs(
    guard: GuardProtocol,
    clean: list[str],
    variables: dict[str, str],
    local: dict[str, str],
    cwd: Path,
) -> tuple[bool, str | None]:
    try:
        diagnostic = diagnostic_files(clean)
    except ValueError as error:
        return (
            True,
            f"cannot inspect process diagnostic: {error}; use literal supported arguments.",
        )
    if diagnostic is not None:
        return True, guard.shell_paths([clean[0], *diagnostic], "unknown", cwd)
    try:
        filesystem = filesystem_operations(clean, variables, cwd, local)
    except ValueError as error:
        return (
            True,
            f"cannot inspect filesystem command: {error}; use supported literal operands.",
        )
    if filesystem is not None:
        return True, _apply_filesystem_operations(guard, filesystem, cwd)
    return False, None


def _check_known_command(
    guard: GuardProtocol,
    program: str,
    clean: list[str],
    state: tuple[dict[str, str], dict[str, str], Path],
) -> tuple[bool, str | None]:
    variables, local, cwd = state
    if program == "jq":
        return True, guard.jq_operation(clean[1:], variables, cwd)
    if program == "ln":
        reason = guard.shell_paths(
            link_targets([shell_value(word, variables) for word in clean[1:]], cwd),
            "unknown",
            cwd,
        )
        if reason is not None:
            return True, reason
    if program in {"sed", "awk", "gawk"}:
        return True, _check_editor_command(guard, program, clean, variables, cwd)
    return _check_diagnostic_and_fs(guard, clean, variables, local, cwd)


def _check_fallback_operands(
    guard: GuardProtocol,
    program: str,
    clean: list[str],
    state: tuple[dict[str, str], dict[str, str], Path],
) -> str | None:
    variables, local, cwd = state
    try:
        operands_input = make_operands(clean, cwd, guard.root) if program == "make" else clean
        mode, values, search_scopes = file_operands(operands_input, local)
    except ValueError as error:
        return f"cannot inspect command operands: {error}; use literal supported arguments."
    resolved = [shell_value(value, variables) for value in values]
    if not resolved and not search_scopes and program in {"ls", "find", *SEARCHERS}:
        resolved = [str(cwd)]
    reason = guard.shell_paths(resolved, mode, cwd)
    if reason is not None:
        return reason
    if search_scopes:
        return guard.search_scopes([shell_value(value, variables) for value in search_scopes], cwd)
    return None


def _check_remaining_command(
    guard: GuardProtocol,
    program: str,
    clean: list[str],
    documents: list[tuple[str, bool]],
    state: tuple[dict[str, str], dict[str, str], list[str], Path],
) -> str | None:
    variables, local, extra_refs, cwd = state
    if guard.passes(clean, cwd) or program in _NOOP_BUILTINS:
        return None
    if program in {"sh", "bash", "zsh"} and (documents or "-c" in clean):
        text = (
            clean[clean.index("-c") + 1]
            if "-c" in clean
            else "\n".join(item[0] for item in documents)
        )
        return guard.bash(text, cwd)
    if program in {"test", "[", "[["} and not any(word in _TEST_FILE_FLAGS for word in clean):
        return None
    reason = guard.shell_paths(
        [part for value in extra_refs for part in candidates(value)], "unknown", cwd
    )
    if reason is not None:
        return reason
    handled, known_reason = _check_known_command(guard, program, clean, (variables, local, cwd))
    if handled:
        return known_reason
    return _check_fallback_operands(guard, program, clean, (variables, local, cwd))


def _update_directory(clean: list[str], variables: dict[str, str], cwd: Path) -> Path | str:
    if len(clean) <= 1:
        return cwd
    value = shell_value(clean[1], variables)
    if "$" in value:
        return "cannot inspect a dynamic working directory; use an explicit path."
    return Path(os.path.normpath(cwd / _expanduser_str(value)))


def _check_expanded_option(guard: GuardProtocol, option: str, mode: str, cwd: Path) -> str | None:
    absolute = _expanduser_str(option)
    if not Path(absolute).is_absolute():
        absolute = str(cwd / absolute)
    if "**" in absolute:
        first = next(
            (index for index, char in enumerate(absolute) if char in "*?["),
            len(absolute),
        )
        prefix = (
            Path(absolute[:first]).parent
            if not absolute[:first].endswith("/")
            else Path(absolute[:first])
        )
        if guard.root.is_relative_to(prefix.resolve()):
            return "a recursive file pattern can enter protected paths; use explicit KB references."
    matched = False
    # A pattern yields its matches lazily, so the path budget ends a large
    # match before the pattern lists it.
    paths_iter = (
        glob.iglob(absolute, recursive=True)  # noqa: PTH207
        if glob.has_magic(absolute)
        else ()
    )
    for path in paths_iter:
        matched = True
        reason = guard.path_check(path, mode)
        if reason is not None:
            return reason
    return guard.path_check(absolute, mode) if not matched else None


def _scope_hits_boundary(guard: GuardProtocol, scope: Path, protected: list[list[str]]) -> bool:
    if guard.root.is_relative_to(scope):
        relative: list[str] = []
    elif scope.is_relative_to(guard.root):
        relative = list(scope.relative_to(guard.root).parts)
    else:
        return False
    for boundary in protected:
        guard.overdue()
        if len(relative) <= len(boundary) and all(
            fnmatch.fnmatchcase(part, pattern)
            for part, pattern in zip(relative, boundary, strict=False)
        ):
            return True
    return False


def _walk_copy_target(guard: GuardProtocol, src: Path, dst: Path, cwd: Path) -> str | None:
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        guard.overdue()
        rel = Path(dirpath).relative_to(src)
        for name in dirnames:
            target = dst / rel / name
            reason = guard.path_check(str(target), "edit")
            if reason is not None:
                return reason
            if target.is_symlink():
                reason = guard.edit_scopes([str(target)], cwd)
                if reason is not None:
                    return reason
        for name in filenames:
            target = dst / rel / name
            reason = guard.path_check(str(target), "edit")
            if reason is not None:
                return reason
    return None


def _unwrap_interpreter_runner(program: str, words: list[str]) -> tuple[bool, list[str]]:
    if INTERPRETER.match(program):
        rest = words[1:]
        if rest[:2] == ["-m", "kb"]:
            return True, []
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        return False, rest
    if program == "kb":
        return True, []
    if "/" not in words[0]:
        # A PATH command such as cat is not a repository script merely
        # because its working directory lies under tools/ or patches/.
        return False, []
    return False, words


def _dispatch_bash_command(
    guard: GuardProtocol,
    clean: list[str],
    documents: list[tuple[str, bool]],
    state: tuple[dict[str, str], dict[str, str], list[str], Path],
) -> tuple[Path, str | None]:
    variables, local, extra_refs, cwd = state
    program = _basename(clean[0])
    if program in DIRECTORY:
        updated = _update_directory(clean, variables, cwd)
        return (cwd, updated) if isinstance(updated, str) else (updated, None)
    handled, special_reason = _check_special_command(
        guard, program, clean, documents, (variables, extra_refs, cwd)
    )
    reason = (
        special_reason
        if handled
        else _check_remaining_command(
            guard, program, clean, documents, (variables, local, extra_refs, cwd)
        )
    )
    return cwd, reason


class _GuardBashMixin:
    def bash(self: GuardProtocol, command: str, cwd: Path | None = None) -> str | None:
        cwd, variables = cwd or self.cwd, dict(os.environ)
        inherited = variables.copy()
        scopes: list[tuple[Path, dict[str, str]]] = []
        for words, documents in literal_loops(commands(command)):
            if words == ["("] and getattr(words[0], "operator", False):
                scopes.append((cwd, variables.copy()))
                continue
            if words == [")"] and getattr(words[0], "operator", False):
                if scopes:
                    cwd, variables = scopes.pop()
                continue
            reason, local, extra_refs, leaf = _prepare_command(
                self, words, variables, inherited, cwd
            )
            if reason is not None:
                return reason
            if not leaf:
                variables = local
                continue
            reason, clean = _check_redirections_and_docs(self, leaf, documents, variables, cwd)
            if reason is not None:
                return reason
            if not clean:
                continue
            cwd, reason = _dispatch_bash_command(
                self, clean, documents, (variables, local, extra_refs, cwd)
            )
            if reason is not None:
                return reason
        return None

    def substitutions(self: GuardProtocol, text: str, cwd: Path) -> str | None:
        """Inspect simple command substitutions; ambiguous guarded forms refuse."""
        if not getattr(text, "expansion", True):
            return None
        pattern = re.compile(r"\$\(([^()]*)\)|`([^`]*)`", re.DOTALL)
        for match in pattern.finditer(text):
            reason = self.bash(
                match.group(1) if match.group(1) is not None else match.group(2), cwd
            )
            if reason is not None:
                return reason
        if "$(" in pattern.sub("", text) or "`" in pattern.sub("", text):
            return "cannot inspect a nested command substitution; use explicit file operands."
        return None

    def shell_paths(self: GuardProtocol, values: Sequence[str], mode: str, cwd: Path) -> str | None:
        for value in values:
            # Numeric file names can be symlinks into a protected tree.
            # Command grammars remove PID/count data before this path check.
            if not value or value == "-":
                continue
            dynamic = re.search(r"[$`]", value)
            if dynamic:
                prefix = value[: dynamic.start()]
                base = Path(prefix) if prefix.endswith("/") else Path(prefix).parent
                if (
                    Path(prefix).is_absolute()
                    and not self.root.is_relative_to(base.resolve())
                    and not base.resolve().is_relative_to(self.root)
                ):
                    continue
                return (
                    "cannot inspect a dynamic file operand; use an explicit path or the KB command."
                )
            # Text with whitespace is a quoted or document value, which no shell
            # or Python call brace-expands; its path-like parts are separate
            # candidates. A shell word with an unquoted brace expands even where
            # an alternative holds a quoted space.
            literal = bool(re.search(r"\s", value)) and not getattr(value, "brace", False)
            if not literal and SEQUENCE.search(value):
                return "cannot inspect a brace sequence; use explicit file operands."
            try:
                options = [value] if literal else expand(value)
            except ValueError as error:
                return f"cannot inspect a brace pattern with {error}; use explicit file operands."
            for option in options:
                reason = _check_expanded_option(self, option, mode, cwd)
                if reason is not None:
                    return reason
        return None

    def search_scopes(self: GuardProtocol, values: Sequence[str], cwd: Path) -> str | None:
        """Refuse non-ignore-aware search in or above protected paths.

        Check explicit operands, then compare declared path boundaries. A glob
        has at least the scope of its fixed directory prefix.
        """
        reason = self.shell_paths(values, "search", cwd)
        if reason is not None:
            return reason
        protected = [tree.split("/") for tree in self.trees]
        protected += [
            pattern.split("/")
            for entry in self.projections
            if entry.get("read") == "guarded" and "#" not in entry["path"]
            for pattern in expand(entry["path"])
        ]
        for value in values:
            if value.startswith(":"):
                return "cannot inspect Git pathspec magic; use rg or `uv run kb find <words>`."
            for option in expand(value):
                path = _strip_glob_prefix(_expanduser_str(option))
                if _scope_hits_boundary(self, (cwd / path).resolve(), protected):
                    return (
                        "the recursive search scope contains protected knowledge; "
                        "use rg for ordinary sources or `uv run kb find <words>`."
                    )
        return None

    def edit_scopes(self: GuardProtocol, values: Sequence[str], cwd: Path) -> str | None:
        """Refuse directory mutations in or above guarded trees or projections.

        Check explicit operands, then compare declared edit boundaries (all
        guarded trees and all projections, regardless of read policy or marked
        section). A glob has at least the scope of its fixed directory prefix.
        """
        reason = self.shell_paths(values, "edit", cwd)
        if reason is not None:
            return reason
        protected = [tree.split("/") for tree in self.trees]
        protected += [
            pattern.split("/")
            for entry in self.projections
            for pattern in expand(split(entry["path"])[0])
        ]
        for value in values:
            if not value or value == "-":
                continue
            literal = bool(re.search(r"\s", value)) and not getattr(value, "brace", False)
            options = [value] if literal else expand(value)
            for option in options:
                path = _strip_glob_prefix(_expanduser_str(option))
                raw = Path(path) if Path(path).is_absolute() else cwd / path
                for scope in (raw.resolve(), Path(os.path.normpath(raw))):
                    if _scope_hits_boundary(self, scope, protected):
                        return (
                            "the directory mutation scope contains protected knowledge or "
                            "projections; use explicit non-protected file paths or the KB command."
                        )
        return None

    def copy_directory_targets(
        self: GuardProtocol, pairs: Sequence[tuple[str, str]], cwd: Path
    ) -> str | None:
        """Check overwritten destinations when recursive cp merges into an existing directory."""
        for source, destination in pairs:
            src = Path(_expanduser_str(source))
            if not src.is_absolute():
                src = cwd / src
            dst = Path(_expanduser_str(destination))
            if not dst.is_absolute():
                dst = cwd / dst
            if not src.is_dir() or not dst.is_dir():
                continue
            if self.relative(str(dst), cwd) is None:
                continue
            reason = _walk_copy_target(self, src, dst, cwd)
            if reason is not None:
                return reason
        return None

    def passes(self: GuardProtocol, words: Sequence[str], cwd: Path | None = None) -> bool:
        """Whether a simple command may name a guarded path."""
        unwrapped = _unwrap(words)
        if not unwrapped:
            return False
        program = _basename(unwrapped[0])
        if program in DIRECTORY:
            return True
        if program == "git":
            return self.git_passes(unwrapped[1:])
        if program == "uv" and unwrapped[1:2] == ["run"]:
            unwrapped = _uv_run(unwrapped[2:])
            if not unwrapped:
                return False
            program = _basename(unwrapped[0])
        direct_pass, remaining = _unwrap_interpreter_runner(program, unwrapped)
        if direct_pass or not remaining:
            return direct_pass
        return (self.relative(remaining[0], cwd) or "").startswith(RUNNERS)

    def git_passes(self: GuardProtocol, words: Sequence[str]) -> bool:
        """Whether git runs an allowed review or maintenance subcommand.

        git_operation checks blob reads and output writes before this list.
        The former show --stat entry retains its narrower compatibility.
        """
        index = 0
        while index < len(words) and words[index].startswith("-"):
            index += 2 if words[index] in ("-C", "-c", "--git-dir", "--work-tree") else 1
        if index >= len(words):
            return False
        subcommand = words[index]
        if subcommand == "show":
            return "show" in self.git or ("--stat" in words[index:] and "show --stat" in self.git)
        return subcommand in self.git
