"""Bash command inspection and scope checks for `tools/kb/hook.py`."""

import fnmatch
import glob
import os
import re
from pathlib import Path

from _hook_commands import (
    SEARCHERS,
    diagnostic_files,
    editor_file_actions,
    editor_inputs,
    file_operands,
    filesystem_operations,
    link_targets,
    make_operands,
)
from _hook_shell import (
    DYNAMIC,
    PATHLIKE,
    SEQUENCE,
    WRAPPERS,
    _assignment,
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

RUNNERS = ("tools/", "patches/")
DIRECTORY = ("cd", "pushd", "popd")
INTERPRETER = re.compile(r"(?:python(?:\d+(?:\.\d+)?)?|bash|sh|zsh)$")


class _GuardBashMixin:
    def bash(self, command, cwd=None):
        cwd, variables = cwd or self.cwd, dict(os.environ)
        inherited = variables.copy()
        scopes = []
        for words, documents in literal_loops(commands(command)):
            if words == ["("] and getattr(words[0], "operator", False):
                scopes.append((cwd, variables.copy()))
                continue
            if words == [")"] and getattr(words[0], "operator", False):
                if scopes:
                    cwd, variables = scopes.pop()
                continue
            for word in words:
                reason = self.substitutions(word, cwd)
                if reason:
                    return reason
            local = variables.copy()
            prefix = list(words)
            wrapper_values = []
            while prefix:
                if _assignment(prefix[0]):
                    key, value = prefix.pop(0).split("=", 1)
                    local[key] = shell_value(value, variables)
                elif (unwrapped := _wrapped(prefix)) is not None:
                    prefix, values = unwrapped
                    wrapper_values += values
                else:
                    break
            # Wrapper option values such as `time -o FILE` and `env -C DIR`
            # may name paths.
            reason = self.shell_paths(
                [shell_value(value, variables) for value in wrapper_values], "unknown", cwd
            )
            if reason:
                return reason
            extra_refs = [value for name, value in local.items() if inherited.get(name) != value]
            executables = []
            leaf = executed(words, executables)
            for executable in executables:
                value = shell_value(executable, variables)
                if "/" in value:
                    reason = self.shell_paths([value], "read", cwd)
                    if reason:
                        return reason
            if not leaf:
                variables = local
                continue
            clean, redirects = redirections(leaf)
            for operator, value in redirects:
                if operator == "<<<":
                    reason = self.substitutions(value, cwd)
                    if reason:
                        return reason
                    continue
                reason = self.shell_paths(
                    [shell_value(value, variables)],
                    "read" if operator in {"<", "<&"} else "edit",
                    cwd,
                )
                if reason:
                    return reason
            if not clean:
                continue
            program = os.path.basename(clean[0])
            for text, quoted in documents:
                if not quoted:
                    reason = self.substitutions(text, cwd)
                    if reason:
                        return reason
            if program in DIRECTORY:
                if len(clean) > 1:
                    value = shell_value(clean[1], variables)
                    if "$" in value:
                        return "cannot inspect a dynamic working directory; use an explicit path."
                    cwd = Path(os.path.normpath(cwd / os.path.expanduser(value)))
                continue
            if program == "git":
                reason = self.git_operation(
                    [shell_value(word, variables) for word in clean[1:]], cwd, local
                )
                if reason:
                    return reason
                continue
            if (
                program == "gh"
                and len(clean) > 2
                and clean[1] in {"issue", "pr"}
                and clean[2] in {"create", "comment", "close", "edit", "reopen", "view"}
            ):
                # Numbers, URLs, branches, and text options are data; only
                # the file options read files.
                files = {"--body-file", "-F", "--template", "-T", "--recover"}
                reason = self.shell_paths(
                    [shell_value(value, variables) for value in option_files(clean[3:], files)],
                    "read",
                    cwd,
                )
                if reason:
                    return reason
                continue
            if program == "gh" and clean[1:2] == ["api"]:
                # The endpoint and the field values are request data.
                reason = self.shell_paths(
                    api_files([shell_value(word, variables) for word in clean[2:]]), "read", cwd
                )
                if reason:
                    return reason
                continue
            if program == "for" and clean[2:3] == ["in"]:
                # A for-list holds data, and its variable stays unknown in the
                # loop body; only a pattern in it lists files.
                values = [shell_value(word, variables) for word in clean[3:]]
                reason = self.shell_paths(
                    [value for value in values if glob.has_magic(DYNAMIC.sub("", value))],
                    "read",
                    cwd,
                )
                if reason:
                    return reason
                continue
            if INTERPRETER.match(program) and program.startswith("python"):
                python_args = clean[1:]
                while (
                    python_args
                    and python_args[0].startswith("-")
                    and python_args[0] not in {"-", "-c", "-m"}
                ):
                    python_args = (
                        python_args[2:] if python_args[0] in {"-W", "-X"} else python_args[1:]
                    )
                stdin = documents and (not python_args or python_args[0] == "-")
                if "-c" in clean or stdin:
                    arguments = (
                        clean[clean.index("-c") + 2 :]
                        if "-c" in clean
                        else clean[clean.index("-") + 1 :]
                        if "-" in clean
                        else []
                    )
                    reason = self.shell_paths(
                        [
                            part
                            for word in arguments
                            for part in candidates(shell_value(word, variables))
                        ],
                        "unknown",
                        cwd,
                    )
                    if reason:
                        return reason
                    source = (
                        clean[clean.index("-c") + 1]
                        if "-c" in clean
                        else "\n".join(item[0] for item in documents)
                    )
                    reason = self.python_operations(source, cwd, extra_refs)
                    if reason:
                        return reason
                    continue
                if len(clean) > 1 and messaging_script(clean[1]):
                    reason = self.shell_paths(
                        [part for value in extra_refs for part in candidates(value)], "unknown", cwd
                    )
                    if reason:
                        return reason
                    values = option_files(clean[2:], {"--file"})
                    reason = self.shell_paths(
                        [shell_value(value, variables) for value in values], "read", cwd
                    )
                    if reason:
                        return reason
                    continue
            if program == "xargs":
                try:
                    invoked = xargs_command(clean[1:])
                except ValueError as error:
                    return f"cannot inspect xargs: {error}; use explicit paths."
                if invoked:
                    if any(getattr(invoked[0], key, False) for key in ("parameter", "expansion")):
                        return "cannot inspect a dynamic xargs command; use an explicit command."
                    executable = shell_value(invoked[0], variables)
                    if "/" in executable or re.search(r"[$`]", executable):
                        reason = self.shell_paths([executable], "read", cwd)
                        if reason:
                            return reason
                    direct = os.path.basename(executable)
                    if direct in WRAPPERS or direct == "uv" or INTERPRETER.match(direct):
                        return "cannot inspect wrapped xargs execution; use a direct command."
                    trusted = direct == "kb" or (
                        direct not in {"git", *DIRECTORY}
                        and "/" in executable
                        and (self.relative(executable, cwd) or "").startswith(RUNNERS)
                    )
                    if direct not in {"printf", "echo", "true", "false", ":"} and not trusted:
                        return "cannot bound filesystem operands supplied by xargs; use explicit paths."
                continue
            if self.passes(clean, cwd):
                continue
            if program in {"sh", "bash", "zsh"} and (documents or "-c" in clean):
                text = (
                    clean[clean.index("-c") + 1]
                    if "-c" in clean
                    else "\n".join(item[0] for item in documents)
                )
                reason = self.bash(text, cwd)
                if reason:
                    return reason
                continue
            # Exit statuses such as `$?` are numbers, not file operands.
            if program in {"printf", "echo", "true", "false", ":", "exit", "return"}:
                continue
            if program in {"test", "[", "[["} and not any(
                word in {"-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-h", "-nt", "-ot", "-ef"}
                for word in clean
            ):
                continue
            reason = self.shell_paths(
                [part for value in extra_refs for part in candidates(value)], "unknown", cwd
            )
            if reason:
                return reason
            if program == "jq":
                reason = self.jq_operation(clean[1:], variables, cwd)
                if reason:
                    return reason
                continue
            if program == "ln":
                reason = self.shell_paths(
                    link_targets([shell_value(word, variables) for word in clean[1:]], cwd),
                    "unknown",
                    cwd,
                )
                if reason:
                    return reason
            if program in {"sed", "awk", "gawk"}:
                try:
                    mode, files, sources = editor_inputs(clean)
                except ValueError as error:
                    return (
                        f"cannot inspect editor operands: {error}; use supported literal options."
                    )
                reason = self.shell_paths(
                    [shell_value(value, variables) for value in files], mode, cwd
                )
                if reason:
                    return reason
                reason = self.shell_paths(
                    [
                        part
                        for source in sources
                        if editor_file_actions(source, program)
                        for part in PATHLIKE.findall(shell_value(source, variables))
                    ],
                    "unknown",
                    cwd,
                )
                if reason:
                    return reason
                continue
            try:
                diagnostic = diagnostic_files(clean)
            except ValueError as error:
                return (
                    f"cannot inspect process diagnostic: {error}; use literal supported arguments."
                )
            if diagnostic is not None:
                reason = self.shell_paths([clean[0], *diagnostic], "unknown", cwd)
                if reason:
                    return reason
                continue
            try:
                filesystem = filesystem_operations(clean, variables, cwd, local)
            except ValueError as error:
                return (
                    f"cannot inspect filesystem command: {error}; use supported literal operands."
                )
            if filesystem is not None:
                for mode, values in filesystem:
                    if mode == "edit_scope":
                        reason = self.edit_scopes(values, cwd)
                    elif mode == "copy_dir":
                        reason = self.copy_directory_targets(values, cwd)
                    else:
                        reason = self.shell_paths(values, mode, cwd)
                    if reason:
                        return reason
                continue
            try:
                if program == "make":
                    clean = make_operands(clean, cwd, self.root)
                mode, values, search_scopes = file_operands(clean, local)
            except ValueError as error:
                return f"cannot inspect command operands: {error}; use literal supported arguments."
            values = [shell_value(value, variables) for value in values]
            if not values and not search_scopes and program in {"ls", "find", *SEARCHERS}:
                values = [str(cwd)]
            reason = self.shell_paths(values, mode, cwd)
            if reason:
                return reason
            if search_scopes:
                reason = self.search_scopes(
                    [shell_value(value, variables) for value in search_scopes], cwd
                )
                if reason:
                    return reason
        return None

    def substitutions(self, text, cwd):
        """Inspect simple command substitutions; ambiguous guarded forms refuse."""
        if not getattr(text, "expansion", True):
            return None
        pattern = re.compile(r"\$\(([^()]*)\)|`([^`]*)`", re.DOTALL)
        for match in pattern.finditer(text):
            reason = self.bash(
                match.group(1) if match.group(1) is not None else match.group(2), cwd
            )
            if reason:
                return reason
        if "$(" in pattern.sub("", text) or "`" in pattern.sub("", text):
            return "cannot inspect a nested command substitution; use explicit file operands."
        return None

    def shell_paths(self, values, mode, cwd):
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
                    os.path.isabs(prefix)
                    and not self.root.is_relative_to(base.resolve())
                    and not base.resolve().is_relative_to(self.root)
                ):
                    continue
                return (
                    "cannot inspect a dynamic file operand; use an explicit path or the KB command."
                )
            # Text with whitespace is a quoted or document value, which no
            # shell or Python call brace-expands; its path-like parts are
            # separate candidates. A shell word with an unquoted brace
            # expands even where an alternative holds a quoted space.
            literal = re.search(r"\s", value) and not getattr(value, "brace", False)
            if not literal and SEQUENCE.search(value):
                return "cannot inspect a brace sequence; use explicit file operands."
            try:
                options = [value] if literal else expand(value)
            except ValueError as error:
                return f"cannot inspect a brace pattern with {error}; use explicit file operands."
            for option in options:
                absolute = os.path.expanduser(option)
                if not os.path.isabs(absolute):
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
                    if self.root.is_relative_to(prefix.resolve()):
                        return "a recursive file pattern can enter protected paths; use explicit KB references."
                matched = False
                # A pattern yields its matches lazily, so the path budget
                # ends a large match before the pattern lists it.
                for path in (
                    glob.iglob(absolute, recursive=True) if glob.has_magic(absolute) else ()
                ):
                    matched = True
                    reason = self.path_check(path, mode)
                    if reason:
                        return reason
                if not matched:
                    reason = self.path_check(absolute, mode)
                    if reason:
                        return reason
        return None

    def search_scopes(self, values, cwd):
        """Refuse non-ignore-aware search in or above protected paths.

        Check explicit operands, then compare declared path boundaries. A glob
        has at least the scope of its fixed directory prefix.
        """
        reason = self.shell_paths(values, "search", cwd)
        if reason:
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
                path = os.path.expanduser(option)
                first = next((index for index, char in enumerate(path) if char in "*?["), None)
                if first is not None:
                    prefix = path[:first]
                    path = prefix if prefix.endswith("/") else str(Path(prefix).parent)
                scope = (cwd / path).resolve()
                if self.root.is_relative_to(scope):
                    relative = []
                elif scope.is_relative_to(self.root):
                    relative = list(scope.relative_to(self.root).parts)
                else:
                    continue
                for boundary in protected:
                    self.overdue()
                    if len(relative) <= len(boundary) and all(
                        fnmatch.fnmatchcase(part, pattern)
                        for part, pattern in zip(relative, boundary)
                    ):
                        return (
                            "the recursive search scope contains protected knowledge; "
                            "use rg for ordinary sources or `uv run kb find <words>`."
                        )
        return None

    def edit_scopes(self, values, cwd):
        """Refuse directory mutations in or above guarded trees or projections.

        Check explicit operands, then compare declared edit boundaries (all
        guarded trees and all projections, regardless of read policy or marked
        section). A glob has at least the scope of its fixed directory prefix.
        """
        reason = self.shell_paths(values, "edit", cwd)
        if reason:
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
            literal = re.search(r"\s", value) and not getattr(value, "brace", False)
            options = [value] if literal else expand(value)
            for option in options:
                path = os.path.expanduser(option)
                first = next((index for index, char in enumerate(path) if char in "*?["), None)
                if first is not None:
                    prefix = path[:first]
                    path = prefix if prefix.endswith("/") else str(Path(prefix).parent)
                raw = Path(path) if os.path.isabs(path) else cwd / path
                for scope in (raw.resolve(), Path(os.path.normpath(raw))):
                    if self.root.is_relative_to(scope):
                        relative = []
                    elif scope.is_relative_to(self.root):
                        relative = list(scope.relative_to(self.root).parts)
                    else:
                        continue
                    for boundary in protected:
                        self.overdue()
                        if len(relative) <= len(boundary) and all(
                            fnmatch.fnmatchcase(part, pattern)
                            for part, pattern in zip(relative, boundary)
                        ):
                            return (
                                "the directory mutation scope contains protected knowledge or "
                                "projections; use explicit non-protected file paths or the KB command."
                            )
        return None

    def copy_directory_targets(self, pairs, cwd):
        """Check overwritten destinations when recursive cp merges into an existing repository directory."""
        for source, destination in pairs:
            src = Path(os.path.expanduser(source))
            if not src.is_absolute():
                src = cwd / src
            dst = Path(os.path.expanduser(destination))
            if not dst.is_absolute():
                dst = cwd / dst
            if not src.is_dir() or not dst.is_dir():
                continue
            if self.relative(str(dst), cwd) is None:
                continue
            for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
                self.overdue()
                rel = Path(dirpath).relative_to(src)
                for name in dirnames:
                    target = dst / rel / name
                    reason = self.path_check(str(target), "edit")
                    if reason:
                        return reason
                    if target.is_symlink():
                        reason = self.edit_scopes([str(target)], cwd)
                        if reason:
                            return reason
                for name in filenames:
                    target = dst / rel / name
                    reason = self.path_check(str(target), "edit")
                    if reason:
                        return reason
        return None

    def passes(self, words, cwd=None):
        """Whether a simple command may name a guarded path."""
        words = _unwrap(words)
        if not words:
            return False
        program = os.path.basename(words[0])
        if program in DIRECTORY:
            return True
        if program == "git":
            return self.git_passes(words[1:])
        if program == "uv" and words[1:2] == ["run"]:
            words = _uv_run(words[2:])
            if not words:
                return False
            program = os.path.basename(words[0])
        if INTERPRETER.match(program):
            words = words[1:]
            if words[:2] == ["-m", "kb"]:
                return True
            while words and words[0].startswith("-"):
                words = words[1:]
            if not words:
                return False
        elif program == "kb":
            return True
        elif "/" not in words[0]:
            # A PATH command such as cat is not a repository script merely
            # because its working directory lies under tools/ or patches/.
            return False
        runner = self.relative(words[0], cwd) or ""
        return runner.startswith(RUNNERS)

    def git_passes(self, words):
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
