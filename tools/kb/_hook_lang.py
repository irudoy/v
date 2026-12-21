"""Git, jq, and inline Python operation inspection for `tools/kb/hook.py`."""

import ast
from collections import Counter
import os
from pathlib import Path
import re

from _hook_commands import git_grep_operands
from _hook_shell import call_name, candidates, option_files, shell_value

# Options of jq that take the next words as their values: data values, and a
# variable name followed by a file that jq reads.
JQ_DATA = {"--arg": 2, "--argjson": 2, "--indent": 1}
JQ_FILES = {"--slurpfile", "--rawfile", "--argfile"}
# Program text that loads jq modules or their metadata from the search path.
JQ_MODULES = re.compile(r"(?<![.\w$])(?:import|include)\b|\bmodulemeta\b")


class _GuardLangMixin:
    def git_operation(self, words, cwd, environment=None):
        index = 0
        while index < len(words) and words[index].startswith("-"):
            if words[index] == "-C" and index + 1 < len(words):
                cwd = cwd / words[index + 1]
            index += 2 if words[index] in {"-C", "-c", "--git-dir", "--work-tree"} else 1
        if index >= len(words):
            return None
        command, args = words[index], words[index + 1 :]
        outputs = option_files(args, {"--output"})
        reason = self.shell_paths(outputs, "edit", cwd)
        if reason:
            return reason
        if command == "commit":
            return self.shell_paths(
                option_files(args, {"-F", "--file", "-t", "--template"}), "read", cwd
            )
        if command == "show":
            revisions = args[: args.index("--")] if "--" in args else args
            for word in revisions:
                if ":" in word and not word.startswith("-"):
                    reason = self.shell_paths([word.split(":", 1)[1]], "read", cwd)
                    if reason:
                        return reason
        if command in {"restore", "checkout", "rm", "mv"}:
            if "--staged" in args and "--worktree" not in args or "--cached" in args:
                return None
            return self.shell_paths(
                [word for word in args if not word.startswith("-")], "edit", cwd
            )
        if command == "grep":
            try:
                files, scopes = git_grep_operands(args)
            except ValueError as error:
                return (
                    f"cannot inspect git grep operands: {error}; use literal supported arguments."
                )
            return self.shell_paths(files, "read", cwd) or self.search_scopes(scopes, cwd)
        if command == "diff" and "--no-index" in args:
            return self.shell_paths(
                [word for word in args if not word.startswith("-")], "read", cwd
            )
        if self.git_passes(words):
            return None
        return self.shell_paths(
            [part for word in args for part in candidates(word)], "unknown", cwd
        )

    def jq_operation(self, words, variables, cwd):
        """Inspect the files that jq reads; its program text is data.

        The first operand is the program, or with `-f` the file that holds
        it, and the later operands are input files, or data after `--args`
        and `--jsonargs`. Module loading reads files that the program names,
        so it is denied, as is a program that a shell expansion supplies.
        """
        program, files, strings, from_file, done, index = None, [], False, False, False, 0
        while index < len(words):
            word = words[index]
            index += 1
            if done or not word.startswith("-") or word == "-":
                if program is None:
                    program = word
                elif not strings:
                    files.append(word)
            elif word == "--":
                done = True
            elif word in JQ_DATA:
                index += JQ_DATA[word]
            elif word in JQ_FILES:
                files += words[index + 1 : index + 2]
                index += 2
            elif word in {"--args", "--jsonargs"}:
                strings = True
            elif word == "--from-file":
                from_file = True
            elif word == "--library-path" or not word.startswith("--") and "L" in word:
                return "cannot inspect jq module loading; use jq without -L, import, or include."
            elif not word.startswith("--") and "f" in word:
                from_file = True
        if program is not None and from_file:
            # A program file may load modules too; its text is inspected.
            source = shell_value(program, variables)
            reason = self.shell_paths([source], "read", cwd)
            if reason:
                return reason
            try:
                text = (cwd / os.path.expanduser(source)).read_text()
            except (OSError, UnicodeDecodeError):
                return "cannot read the jq program file; use a literal program or a readable file."
            if JQ_MODULES.search(text):
                return "cannot inspect jq module loading; use jq without -L, import, or include."
        elif program is not None:
            if getattr(program, "parameter", False):
                return "cannot inspect a jq program that a shell expansion supplies; use a literal program."
            if JQ_MODULES.search(program):
                return "cannot inspect jq module loading; use jq without -L, import, or include."
        return self.shell_paths([shell_value(word, variables) for word in files], "read", cwd)

    def python_operations(self, source, cwd, extra_refs=()):
        """Inspect finite literal file forms; unknown uses of protected data refuse."""
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return "cannot inspect the Python program; use complete literal file operations."
        assignments = []
        for item in ast.walk(tree):
            if (
                isinstance(item, ast.Assign)
                and len(item.targets) == 1
                and isinstance(item.targets[0], ast.Name)
            ):
                assignments.append((item.targets[0].id, item.value))
            if isinstance(item, ast.withitem) and isinstance(item.optional_vars, ast.Name):
                assignments.append((item.optional_vars.id, item.context_expr))
        # Every binding of each name. A name that another form also binds (a
        # loop, tuple or walrus target, an augmented or annotated assignment,
        # an import, an except or match capture, a parameter, global, nonlocal
        # or del) has no literal value to resolve.
        stores = Counter()
        for item in ast.walk(tree):
            if isinstance(item, ast.Name) and not isinstance(item.ctx, ast.Load):
                stores[item.id] += 1
            elif isinstance(item, ast.alias):
                stores[item.asname or item.name.split(".")[0]] += 1
            elif isinstance(item, (ast.Global, ast.Nonlocal)):
                stores.update(item.names)
            elif isinstance(item, ast.arg):
                stores[item.arg] += 1
            elif isinstance(item, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and item.name:
                stores[item.name] += 1
            elif isinstance(item, ast.MatchMapping) and item.rest:
                stores[item.rest] += 1
        bindings = {name: value for name, value in assignments if stores[name] == 1}

        def path(node, visited=()):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name) and node.id in bindings and node.id not in visited:
                return path(bindings[node.id], (*visited, node.id))
            if (
                isinstance(node, ast.Call)
                and call_name(node.func).split(".")[-1] == "open"
                and node.args
            ):
                return path(node.args[0], visited)
            if (
                isinstance(node, ast.Call)
                and call_name(node.func).split(".")[-1] == "Path"
                and node.args
            ):
                # Path joins all of its arguments.
                parts = [path(arg, visited) for arg in node.args]
                return None if None in parts else str(Path(*parts))
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
                left, right = path(node.left, visited), path(node.right, visited)
                if left is not None and right is not None:
                    return str(Path(left) / right) if isinstance(node.op, ast.Div) else left + right
            return None

        protected = any(
            self.shell_paths(candidates(value), "unknown", cwd) for value in extra_refs
        ) or any(
            self.shell_paths(candidates(node.value), "unknown", cwd)
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
        imports = {
            alias.asname or alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        if protected:
            allowed = {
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
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    return "cannot inspect custom Python operations on protected references; use the KB command."
                if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Attribute) for target in node.targets
                ):
                    return "cannot inspect rebound Python operations on protected references; use the KB command."
                # A namespace such as `sys.modules[...].__dict__` rebinds a
                # name without a binding form.
                if (
                    isinstance(node, ast.Attribute)
                    and (node.attr.startswith("__") or node.attr == "modules")
                    or isinstance(node, ast.Name)
                    and node.id.startswith("__")
                ):
                    return "cannot inspect Python namespace access on protected references; use the KB command."
                if isinstance(node, ast.Import) and any(
                    alias.name.split(".")[0] not in allowed for alias in node.names
                ):
                    return "cannot inspect external Python operations on protected references; use the KB command."
                if (
                    isinstance(node, ast.ImportFrom)
                    and (node.module or "").split(".")[0] not in allowed
                ):
                    return "cannot inspect external Python operations on protected references; use the KB command."

        def data(node, visited=()):
            if isinstance(node, ast.Constant):
                return True
            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                return all(data(item, visited) for item in node.elts)
            if isinstance(node, ast.Dict):
                return all(data(item, visited) for item in node.values)
            if isinstance(node, ast.Subscript):
                return data(node.value, visited)
            if isinstance(node, ast.Name):
                # Repeated literal-data transformations are finite too. Every
                # preceding assignment must be data; file operands still use
                # the unique-binding resolver above. A name that another form
                # also binds is not data.
                if sum(name == node.id for name, _ in assignments) != stores[node.id]:
                    return False
                values = [
                    value
                    for name, value in assignments
                    if name == node.id
                    and (value.lineno, value.col_offset) < (node.lineno, node.col_offset)
                ]
                return bool(values) and all(
                    id(value) not in visited and data(value, (*visited, id(value)))
                    for value in values
                )
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                name = call_name(node.func)
                if name.split(".")[0] in {"json", "tomllib", "hashlib", "datetime", "re"}:
                    return True
                if node.func.attr == "read_text" and path(node.func.value) is not None:
                    return True
                return data(node.func.value, visited) and node.func.attr in {
                    "split",
                    "rsplit",
                    "strip",
                    "partition",
                    "replace",
                    "decode",
                    "encode",
                    "get",
                }
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"str", "bytes", "repr"}
            ):
                return node.func.id not in bindings and node.func.id not in imports
            return False

        readers = {
            "read_text",
            "read_bytes",
            "read",
            "readline",
            "readlines",
            "glob",
            "rglob",
            "iterdir",
        }
        writers = {
            "write_text",
            "write_bytes",
            "write",
            "unlink",
            "rename",
            "replace",
            "touch",
            "mkdir",
        }
        safe = {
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
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            name = call_name(call.func).split(".")[-1]
            value, mode = None, "read"
            if protected and isinstance(call.func, ast.Name) and name in safe and stores[name]:
                return "cannot inspect a rebound Python operation on protected references; use the KB command."
            if name == "Path":
                value = path(call) if call.args else None
            elif name == "open":
                method = isinstance(call.func, ast.Attribute)
                value = (
                    path(call.func.value) if method else path(call.args[0]) if call.args else None
                )
                position = 0 if method else 1
                flags = next(
                    (path(item.value) for item in call.keywords if item.arg == "mode"),
                    path(call.args[position]) if len(call.args) > position else "r",
                )
                if flags is None and protected:
                    return "cannot inspect dynamic Python file mode; use an explicit mode."
                mode = "edit" if any(flag in (flags or "") for flag in "wax+") else "read"
            elif isinstance(call.func, ast.Attribute) and name in readers | writers:
                operand = call.func.value
                value = path(operand)
                mode = "edit" if name in writers else "read"
                # String replacement is data, unlike Path.replace(), which
                # takes one argument, and os.replace().
                module = isinstance(operand, ast.Name) and operand.id in imports
                if name == "replace" and (data(operand) or len(call.args) >= 2 and not module):
                    continue
                if name in {"rename", "replace"} and call.args:
                    destination = path(call.args[0])
                    if destination is None and protected:
                        return "cannot inspect a dynamic Python destination; use an explicit path."
                    if destination is not None:
                        reason = self.shell_paths([destination], "edit", cwd)
                        if reason:
                            return reason
            elif protected and name not in safe:
                return "cannot inspect an unknown Python operation on protected references; use the KB command."
            else:
                continue
            if value is None:
                # A dynamic operand may reach a guarded file through a link
                # or a rebound namespace, so it is not inspected.
                if protected:
                    return "cannot inspect a dynamic Python file operand; use the KB command."
            else:
                reason = self.shell_paths([value], mode, cwd)
                if reason:
                    return reason
        return None
