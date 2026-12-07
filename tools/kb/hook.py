#!/usr/bin/env python3
"""The access guard of the knowledge model (tools/kb/SPEC.md, section 15).

Claude Code, Codex, and Antigravity run this hook before the registered file
and shell tools. Codex reports shell commands as Bash and file patches as
apply_patch. Antigravity sends camelCase toolCall payloads with conversationId
and reads denial decisions from top-level decision/reason JSON (empty stdout
passes through to the normal permission flow). It reads the tool call as JSON
on standard input and
denies a call that reads or searches a guarded tree or projection, or edits a
guarded tree or any projection, with a reason that names the command to use.
It uses only the standard library and reads its lists from
tools/kb/config.toml (`[guard]`) and tools/kb/projections.toml. `kb guard` records a session override; without an override,
`KB_GUARD=off` in the hook environment disables it.

Shell inspection preserves quotes, operators, subshell directories and raw
here-documents. Filesystem commands use closed option contracts; xargs accepts
only direct trusted commands and literal formatting. File operands,
redirections, substitutions and selected Git
operations have access checks; literal draft and message bodies remain data.
The program text of jq is data apart from module loading, and its input and
program files are read operands. A brace pattern expands to a bounded number
of alternatives, beyond which the check denies, and a brace sequence denies.
A relative link target resolves against the directory of its link.
Inline Python supports finite literal file and metadata forms, with a
conservative refusal for unknown operations involving protected references.
A name that the program binds more than once has no literal value, and a
dynamic operand or namespace access in a program that names a protected
reference is denied.
Trusted `kb` and repository runners keep their input access after
shell substitutions and redirections have been checked. An unsupported Python
interpreter produces a deliberate denial, and any other failure denies the
call with exit status 2.
"""

import ast
from collections import Counter
import contextlib
import fnmatch
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sys
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path("tools/kb/config.toml")
PROJECTIONS = Path("tools/kb/projections.toml")
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
AGY_READS = ("read_file", "view_file", "view_file_outline", "view_code_item")
RUNNERS = ("tools/", "patches/")
DIRECTORY = ("cd", "pushd", "popd")
# Prefixes that run the rest of the command line as a command, with their
# options that take the next word as their value. timeout also takes a
# duration before the command, and env -S splits its value into words.
WRAPPERS = {
    "command": frozenset(),
    "env": frozenset({"-C", "--chdir", "-S", "--split-string", "-u", "--unset"}),
    "exec": frozenset({"-a"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
}
# Reserved words that start a condition or a body before a simple command.
KEYWORDS = frozenset({"!", "do", "elif", "else", "if", "then", "until", "while"})
INTERPRETER = re.compile(r"(?:python(?:\d+(?:\.\d+)?)?|bash|sh|zsh)$")
# Options of `uv run` that take the next word as their value.
UV_VALUES = {"--project", "--directory", "--package", "--with", "--with-editable",
             "--with-requirements", "--python", "-p", "--env-file", "--extra", "--group",
             "--index", "--default-index"}
# Search programs whose default input directory also needs a check.
SEARCHERS = {"ack", "ag", "egrep", "fgrep", "grep", "rg"}
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([^\s'\"<>|&;()]+)\2")
PATHLIKE = re.compile(r"[^\s'\"`()\[\]{},:;=<>|&$]+")
DYNAMIC = re.compile(r"\$\([^()]*\)|`[^`]*`|\$\{?\w+\}?")
BRACES = re.compile(r"\{([^{}]*)\}")
# A brace sequence such as `{0..9}` or `{a..z}`, which a shell expands.
SEQUENCE = re.compile(r"\{[^{},]*\.\.[^{},]*\}")
# The alternatives of one brace pattern that a path check expands at most.
EXPANSIONS = 256
# Options of jq that take the next words as their values: data values, and a
# variable name followed by a file that jq reads.
JQ_DATA = {"--arg": 2, "--argjson": 2, "--indent": 1}
JQ_FILES = {"--slurpfile", "--rawfile", "--argfile"}
# Program text that loads jq modules or their metadata from the search path.
JQ_MODULES = re.compile(r"(?<![.\w$])(?:import|include)\b|\bmodulemeta\b")
# An edit reason lists the inputs of a projection up to this many.
LISTED_INPUTS = 4
# The budget of one decision. Claude Code lets a PreToolUse call proceed when
# its hook times out, so the guard denies a call whose inspection checks more
# paths or takes longer instead of running into that timeout.
PATH_BUDGET = 10_000
DECISION_SECONDS = 5.0


def session_key(session_id):
    """Canonical UUID of an explicit root session, or None."""
    try:
        return str(uuid.UUID(session_id)) if isinstance(session_id, str) else None
    except ValueError:
        return None


def session_state_path(root, session_id):
    """Local state keyed by the canonical project path and root session UUID."""
    key = session_key(session_id)
    if key is None:
        raise ValueError("an explicit session UUID is required")
    project = str(Path(root).resolve())
    digest = hashlib.sha256(project.encode("utf-8")).hexdigest()
    return Path.home() / ".local/state/vq-kb-guard" / digest / f"{key}.json"


def session_mode(root, session_id):
    """Read a valid override; missing or malformed state grants no exception."""
    key = session_key(session_id)
    if key is None:
        return None
    try:
        state = json.loads(session_state_path(root, key).read_text(encoding="utf-8"))
        if (isinstance(state, dict) and type(state.get("version")) is int
                and state["version"] == 1
                and state.get("project") == str(Path(root).resolve())
                and state.get("session_id") == key and state.get("mode") in ("on", "off")):
            return state["mode"]
    except (OSError, ValueError):
        pass
    return None


def set_session_mode(root, session_id, mode):
    """Atomically persist only this project's session override."""
    if mode not in ("on", "off"):
        raise ValueError("guard mode must be on or off")
    path = session_state_path(root, session_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    state = {"version": 1, "project": str(Path(root).resolve()),
             "session_id": session_key(session_id), "mode": mode}
    descriptor, name = tempfile.mkstemp(prefix=".session-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.write("\n")
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return path


def load(root=ROOT):
    """(trees, git allow list, active projections) of the repository at `root`."""
    import tomllib

    def read(path):
        return tomllib.loads((root / path).read_text(encoding="utf-8"))

    config = read(CONFIG).get("guard", {})
    projections = read(PROJECTIONS).get("projection", [])
    return (tuple(tree.rstrip("/") for tree in config.get("trees", ())),
            tuple(config.get("git", ())), projections)


class Overrun(BaseException):
    """A decision that exceeds its path or time budget.

    It derives from BaseException so that no handler of an inspection step
    takes it for an ordinary failure of that step."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def slow(seconds):
    """The Overrun of a decision that runs longer than `seconds`."""
    return Overrun(f"the call takes more than {seconds:g} s to inspect; "
                   "use explicit file operands.")


@contextlib.contextmanager
def time_budget(seconds):
    """Raise Overrun once `seconds` pass. The interruption needs SIGALRM in
    the main thread and no other real-time timer; elsewhere the decision
    checks its deadline at each shell path and at its end."""
    if (not hasattr(signal, "setitimer")
            or threading.current_thread() is not threading.main_thread()
            or signal.getitimer(signal.ITIMER_REAL)[0]):
        yield
        return
    armed = True

    def expire(_signum, _frame):
        if armed:
            raise slow(seconds)

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        armed = False
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def split(path):
    """(file, section) of a projection path `<file>#<section>`."""
    file, _, section = path.partition("#")
    return file, section or None


def expand(pattern, limit=EXPANSIONS):
    """The patterns of a path whose `{a,b}` lists alternatives, in order.
    More than `limit` alternatives raise ValueError instead of growing with
    the product of the lists."""
    found, pending = [], [pattern]
    while pending:
        item = pending.pop()
        match = BRACES.search(item)
        if match is None:
            found.append(item)
        else:
            pending.extend(reversed([item[:match.start()] + choice + item[match.end():]
                                     for choice in match.group(1).split(",")]))
        # Every pending item yields at least one alternative.
        if len(found) + len(pending) > limit:
            raise ValueError(f"more than {limit} alternatives")
    return found


def matches(pattern, relative):
    """Whether a repository path matches a projection path pattern, segment by
    segment, so that `*` stays inside one directory."""
    names = relative.split("/")
    for option in expand(pattern):
        parts = option.split("/")
        if len(parts) == len(names) and all(
                fnmatch.fnmatchcase(name, part) for part, name in zip(parts, names)):
            return True
    return False


def markers(name):
    return f"<!-- {name}:begin -->", f"<!-- {name}:end -->"


class Guard:
    def __init__(self, root=ROOT, cwd=None):
        self.root = Path(root).resolve()
        self.cwd = Path(cwd) if cwd else self.root
        self.trees, self.git, self.projections = load(self.root)
        # The paths that the current decision has checked, and the monotonic
        # time by which it ends.
        self.checked = 0
        self.deadline = float("inf")

    # Paths ---------------------------------------------------------------

    def relative(self, text, cwd=None):
        """The repository path of a file path, or None outside the repository;
        a symbolic link counts as its target."""
        if not text:
            return None
        path = Path(os.path.expanduser(text))
        if not path.is_absolute():
            path = (cwd or self.cwd) / path
        for candidate in (path.resolve(), Path(os.path.normpath(path))):
            try:
                relative = candidate.relative_to(self.root).as_posix()
            except ValueError:
                continue
            return "" if relative == "." else relative
        return None

    def tree(self, relative):
        """The guarded tree that holds a repository path."""
        if not relative:
            return None
        return next((tree for tree in self.trees
                     if relative == tree or relative.startswith(tree + "/")), None)

    def projection(self, relative):
        """The active projection entry of a generated file."""
        if not relative:
            return None
        return next((entry for entry in self.projections
                     if matches(split(entry["path"])[0], relative)), None)

    def guarded(self, relative):
        """A guarded tree, or the path of a guarded projection, that holds a
        repository path; None for any other path. A directory above them is
        open: `.ignore` keeps its searches out of them."""
        tree = self.tree(relative)
        if tree:
            return tree + "/"
        entry = self.projection(relative)
        if entry and entry.get("read") == "guarded" and "#" not in entry["path"]:
            return entry["path"]
        return None

    # Decisions -----------------------------------------------------------

    def decide(self, tool, arguments):
        """The reason to deny a tool call, or None to let it pass. A call
        whose inspection exceeds PATH_BUDGET or DECISION_SECONDS is denied."""
        self.checked = 0
        self.deadline = time.monotonic() + DECISION_SECONDS
        try:
            with time_budget(DECISION_SECONDS):
                reason = self._decide(tool, arguments)
                if reason is None:
                    self.overdue()
                return reason
        except Overrun as overrun:
            return overrun.reason
        finally:
            self.deadline = float("inf")

    def overdue(self):
        """Raise Overrun once the decision passes its deadline."""
        if time.monotonic() > self.deadline:
            raise slow(DECISION_SECONDS)

    def _decide(self, tool, arguments):
        if tool in EDITS:
            return self.edit(arguments)
        if tool == "Read":
            return self.read(arguments.get("file_path"))
        if tool in ("Grep", "Glob"):
            return self.search(tool, arguments)
        if tool == "Bash":
            workdir = arguments.get("workdir")
            cwd = self.cwd / workdir if workdir else self.cwd
            return self.bash(arguments.get("command", ""), cwd)
        if tool == "apply_patch":
            return self.patch(arguments.get("command", ""))
        if tool in AGY_READS:
            return self.read(arguments.get("Path") or arguments.get("AbsolutePath")
                             or arguments.get("File"))
        if tool == "edit_file":
            return self.edit({
                "file_path": arguments.get("Path"),
                "old_string": arguments.get("Target", ""),
                "new_string": arguments.get("Replacement", ""),
                "replace_all": True,
            })
        if tool == "write_file":
            return self.write_file(arguments)
        if tool == "write_to_file":
            path = arguments.get("TargetFile") or arguments.get("Path")
            content = arguments.get("CodeContent")
            if content is None:
                content = arguments.get("Content", "")
            return self.edit({"file_path": path,
                              "content": content if isinstance(content, str) else ""})
        if tool == "replace_file_content":
            return self.edit({
                "file_path": arguments.get("TargetFile") or arguments.get("Path"),
                "old_string": arguments.get("TargetContent", ""),
                "new_string": arguments.get("ReplacementContent", ""),
                "replace_all": bool(arguments.get("AllowMultiple")),
            })
        if tool == "multi_replace_file_content":
            path = arguments.get("TargetFile") or arguments.get("Path")
            chunks = arguments.get("ReplacementChunks")
            if isinstance(chunks, list) and chunks:
                edits = [
                    {
                        "old_string": item.get("TargetContent", ""),
                        "new_string": item.get("ReplacementContent", ""),
                        "replace_all": bool(item.get("AllowMultiple")),
                    }
                    for item in chunks if isinstance(item, dict)
                ]
                if edits:
                    return self.edit({"file_path": path, "edits": edits})
            return self.edit({"file_path": path, "content": ""})
        if tool == "grep_search":
            return self.search("Grep", {"path": arguments.get("SearchPath") or arguments.get("Path")})
        if tool == "find_by_name":
            return self.search("Glob", {
                "path": arguments.get("SearchDirectory") or arguments.get("Path"),
                "pattern": arguments.get("Pattern", ""),
            })
        if tool == "list_dir":
            return self.search("Grep", {"path": arguments.get("DirectoryPath") or arguments.get("Path")})
        if tool == "run_command":
            workdir = arguments.get("Cwd") or arguments.get("cwd")
            cwd = self.cwd / workdir if workdir else self.cwd
            return self.bash(arguments.get("CommandLine", ""), cwd)
        return None

    def write_file(self, arguments):
        """Inspect Antigravity write_file, preserving marked sections on Append."""
        path = arguments.get("Path")
        raw = arguments.get("Content", "")
        content = raw if isinstance(raw, str) else ""
        if arguments.get("Append"):
            relative = self.relative(path)
            if relative:
                try:
                    existing = (self.root / relative).read_text(encoding="utf-8")
                except OSError:
                    existing = ""
                content = existing + content
        return self.edit({"file_path": path, "content": content})

    def patch(self, command):
        """Inspect every source and destination of a Codex file patch.

        Reconstruct only marked projections, without writing any file, so an
        edit outside their generated section stays open as it does for Edit.
        An uninspectable patch is denied rather than skipping its paths.
        """
        try:
            changes = patch_files(command)
        except (TypeError, ValueError) as error:
            return f"cannot inspect apply_patch: {error}; use a complete file patch."
        for change in changes:
            path, move = change["path"], change.get("move")
            whole = change["kind"] != "Update" or move is not None
            reason = self.edit({"file_path": path, **({"content": ""} if whole else {})})
            if reason:
                return reason
            if move:
                reason = self.edit({"file_path": move, "content": ""})
                if reason:
                    return reason
            relative = self.relative(path)
            entry = self.projection(relative)
            if change["kind"] == "Update" and entry and "#" in entry["path"]:
                try:
                    original = (self.root / relative).read_text(encoding="utf-8")
                    content = patched_text(original, change["body"])
                except (OSError, ValueError) as error:
                    return (f"cannot inspect apply_patch of {entry['path']}: {error}; "
                            f"regenerate it with `{entry['generator']}`.")
                reason = self.edit({"file_path": path, "content": content})
                if reason:
                    return reason
        return None

    def edit(self, arguments):
        relative = self.relative(arguments.get("file_path") or arguments.get("notebook_path"))
        tree = self.tree(relative)
        if tree == "kb":
            return (f"{relative} belongs to the knowledge model and changes only through kb: "
                    "`uv run kb sync` draws the generated names of kb/names.csv, and the "
                    "write commands of tools/kb/SPEC.md section 12.3 change entity files.")
        if tree:
            return (f"{relative} is the L0 export of its layout: rerun "
                    "`tools/ghidra/export-l0.sh` instead of editing it.")
        entry = self.projection(relative)
        if entry is None:
            return None
        file, section = split(entry["path"])
        if section and not self.touches_section(relative, section, arguments):
            return None
        inputs = entry.get("inputs", ())
        inputs = (", ".join(inputs) if 0 < len(inputs) <= LISTED_INPUTS
                  else f"the inputs that {PROJECTIONS.as_posix()} lists")
        what = f"the {section} section of {file}" if section else relative
        return (f"{what} is generated by `{entry['generator']}`; edit {inputs} and "
                "regenerate it.")

    def touches_section(self, relative, name, arguments):
        """Whether an edit changes the marked section of a file or its markers."""
        try:
            text = (self.root / relative).read_text(encoding="utf-8")
        except OSError:
            return False
        begin, end = markers(name)
        start, stop = text.find(begin), text.find(end)
        if start < 0 or stop < start:
            return False
        stop += len(end)
        if "content" in arguments:
            new = arguments["content"]
            first, last = new.find(begin), new.find(end)
            return first < 0 or last < first or new[first:last + len(end)] != text[start:stop]
        for item in arguments.get("edits") or [arguments]:
            old = item.get("old_string", "")
            index = text.find(old) if old else -1
            while index >= 0:
                if index < stop and index + len(old) > start:
                    return True
                if not item.get("replace_all"):
                    break
                index = text.find(old, index + 1)
        return False

    def read(self, file_path):
        relative = self.relative(file_path)
        tree = self.tree(relative)
        if tree == "kb":
            return f"{relative} is a knowledge file: {knowledge(relative)}"
        if tree:
            parts = relative.split("/")
            layout = parts[1] if len(parts) > 2 else "<layout>"
            return (f"{relative} is L0: ask `uv run kb at {layout}:<address>`, "
                    f"`uv run kb code {layout}:<address>`, or `uv run kb cypher \"<query>\"`.")
        if self.guarded(relative):
            return (f"{relative} is a guarded projection: ask `uv run kb show <ref>`, "
                    "`uv run kb where <ref>`, or `uv run kb find <words>`.")
        return None

    def search(self, tool, arguments):
        base = arguments.get("path") or str(self.cwd)
        places = [base]
        if tool == "Glob":
            prefix = []
            for part in arguments.get("pattern", "").split("/"):
                if any(char in part for char in "*?[{"):
                    break
                prefix.append(part)
            if prefix:
                places.append(os.path.join(base, *prefix))
        for place in places:
            relative = self.relative(place)
            guarded = self.guarded(relative)
            if guarded:
                return (f"{relative} lies in {guarded}, whose knowledge kb answers: search "
                        "with `uv run kb find <words>`.")
        return None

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
            reason = self.shell_paths([shell_value(value, variables) for value in wrapper_values],
                                      "unknown", cwd)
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
                reason = self.shell_paths([shell_value(value, variables)],
                    "read" if operator in {"<", "<&"} else "edit", cwd)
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
                reason = self.git_operation([shell_value(word, variables) for word in clean[1:]], cwd, local)
                if reason:
                    return reason
                continue
            if (program == "gh" and len(clean) > 2 and clean[1] in {"issue", "pr"}
                    and clean[2] in {"create", "comment", "close", "edit", "reopen", "view"}):
                # Numbers, URLs, branches, and text options are data; only
                # the file options read files.
                files = {"--body-file", "-F", "--template", "-T", "--recover"}
                reason = self.shell_paths([shell_value(value, variables)
                    for value in option_files(clean[3:], files)], "read", cwd)
                if reason:
                    return reason
                continue
            if program == "gh" and clean[1:2] == ["api"]:
                # The endpoint and the field values are request data.
                reason = self.shell_paths(api_files([shell_value(word, variables)
                    for word in clean[2:]]), "read", cwd)
                if reason:
                    return reason
                continue
            if program == "for" and clean[2:3] == ["in"]:
                # A for-list holds data, and its variable stays unknown in the
                # loop body; only a pattern in it lists files.
                values = [shell_value(word, variables) for word in clean[3:]]
                reason = self.shell_paths([value for value in values
                    if glob.has_magic(DYNAMIC.sub("", value))], "read", cwd)
                if reason:
                    return reason
                continue
            if INTERPRETER.match(program) and program.startswith("python"):
                python_args = clean[1:]
                while python_args and python_args[0].startswith("-") and python_args[0] not in {"-", "-c", "-m"}:
                    python_args = python_args[2:] if python_args[0] in {"-W", "-X"} else python_args[1:]
                stdin = documents and (not python_args or python_args[0] == "-")
                if "-c" in clean or stdin:
                    arguments = (clean[clean.index("-c") + 2:] if "-c" in clean
                                 else clean[clean.index("-") + 1:] if "-" in clean else [])
                    reason = self.shell_paths([part for word in arguments
                        for part in candidates(shell_value(word, variables))], "unknown", cwd)
                    if reason:
                        return reason
                    source = (clean[clean.index("-c") + 1] if "-c" in clean
                              else "\n".join(item[0] for item in documents))
                    reason = self.python_operations(source, cwd, extra_refs)
                    if reason:
                        return reason
                    continue
                if len(clean) > 1 and messaging_script(clean[1]):
                    reason = self.shell_paths([part for value in extra_refs for part in candidates(value)], "unknown", cwd)
                    if reason:
                        return reason
                    values = option_files(clean[2:], {"--file"})
                    reason = self.shell_paths([shell_value(value, variables) for value in values], "read", cwd)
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
                        direct not in {"git", *DIRECTORY} and "/" in executable
                        and (self.relative(executable, cwd) or "").startswith(RUNNERS))
                    if direct not in {"printf", "echo", "true", "false", ":"} and not trusted:
                        return "cannot bound filesystem operands supplied by xargs; use explicit paths."
                continue
            if self.passes(clean, cwd):
                continue
            if program in {"sh", "bash", "zsh"} and (documents or "-c" in clean):
                text = (clean[clean.index("-c") + 1] if "-c" in clean
                        else "\n".join(item[0] for item in documents))
                reason = self.bash(text, cwd)
                if reason:
                    return reason
                continue
            # Exit statuses such as `$?` are numbers, not file operands.
            if program in {"printf", "echo", "true", "false", ":", "exit", "return"}:
                continue
            if program in {"test", "[", "[["} and not any(
                    word in {"-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-h", "-nt", "-ot", "-ef"} for word in clean):
                continue
            reason = self.shell_paths([part for value in extra_refs for part in candidates(value)], "unknown", cwd)
            if reason:
                return reason
            if program == "jq":
                reason = self.jq_operation(clean[1:], variables, cwd)
                if reason:
                    return reason
                continue
            if program == "ln":
                reason = self.shell_paths(link_targets([shell_value(word, variables)
                    for word in clean[1:]], cwd), "unknown", cwd)
                if reason:
                    return reason
            if program in {"sed", "awk", "gawk"}:
                try:
                    mode, files, sources = editor_inputs(clean)
                except ValueError as error:
                    return f"cannot inspect editor operands: {error}; use supported literal options."
                reason = self.shell_paths([shell_value(value, variables) for value in files], mode, cwd)
                if reason:
                    return reason
                reason = self.shell_paths([part for source in sources
                    if editor_file_actions(source, program)
                    for part in PATHLIKE.findall(shell_value(source, variables))], "unknown", cwd)
                if reason:
                    return reason
                continue
            try:
                diagnostic = diagnostic_files(clean)
            except ValueError as error:
                return f"cannot inspect process diagnostic: {error}; use literal supported arguments."
            if diagnostic is not None:
                reason = self.shell_paths([clean[0], *diagnostic], "unknown", cwd)
                if reason:
                    return reason
                continue
            try:
                filesystem = filesystem_operations(clean, variables, cwd, local)
            except ValueError as error:
                return f"cannot inspect filesystem command: {error}; use supported literal operands."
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
                reason = self.search_scopes([shell_value(value, variables) for value in search_scopes], cwd)
                if reason:
                    return reason
        return None

    def substitutions(self, text, cwd):
        """Inspect simple command substitutions; ambiguous guarded forms refuse."""
        if not getattr(text, "expansion", True):
            return None
        pattern = re.compile(r"\$\(([^()]*)\)|`([^`]*)`", re.DOTALL)
        for match in pattern.finditer(text):
            reason = self.bash(match.group(1) if match.group(1) is not None else match.group(2), cwd)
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
                prefix = value[:dynamic.start()]
                base = Path(prefix) if prefix.endswith("/") else Path(prefix).parent
                if (os.path.isabs(prefix) and not self.root.is_relative_to(base.resolve())
                        and not base.resolve().is_relative_to(self.root)):
                    continue
                return "cannot inspect a dynamic file operand; use an explicit path or the KB command."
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
                    first = next((index for index, char in enumerate(absolute) if char in "*?["), len(absolute))
                    prefix = Path(absolute[:first]).parent if not absolute[:first].endswith("/") else Path(absolute[:first])
                    if self.root.is_relative_to(prefix.resolve()):
                        return "a recursive file pattern can enter protected paths; use explicit KB references."
                matched = False
                # A pattern yields its matches lazily, so the path budget
                # ends a large match before the pattern lists it.
                for path in glob.iglob(absolute, recursive=True) if glob.has_magic(absolute) else ():
                    matched = True
                    reason = self.path_check(path, mode)
                    if reason:
                        return reason
                if not matched:
                    reason = self.path_check(absolute, mode)
                    if reason:
                        return reason
        return None

    def path_check(self, path, mode):
        """The reason to deny one shell path, counted against PATH_BUDGET."""
        self.overdue()
        self.checked += 1
        if self.checked > PATH_BUDGET:
            raise Overrun(f"the call names more than {PATH_BUDGET} paths; "
                          "use explicit file operands.")
        if mode == "search":
            return self.search("Grep", {"path": path})
        if mode in {"edit", "unknown"}:
            reason = self.edit({"file_path": path, "content": ""})
            if reason:
                return reason
        return self.read(path)

    def search_scopes(self, values, cwd):
        """Refuse non-ignore-aware search in or above protected paths.

        Check explicit operands, then compare declared path boundaries. A glob
        has at least the scope of its fixed directory prefix.
        """
        reason = self.shell_paths(values, "search", cwd)
        if reason:
            return reason
        protected = [tree.split("/") for tree in self.trees]
        protected += [pattern.split("/") for entry in self.projections
                      if entry.get("read") == "guarded" and "#" not in entry["path"]
                      for pattern in expand(entry["path"])]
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
                    if (len(relative) <= len(boundary) and all(fnmatch.fnmatchcase(part, pattern)
                            for part, pattern in zip(relative, boundary))):
                        return ("the recursive search scope contains protected knowledge; "
                                "use rg for ordinary sources or `uv run kb find <words>`.")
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
        protected += [pattern.split("/") for entry in self.projections
                      for pattern in expand(split(entry["path"])[0])]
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
                        if (len(relative) <= len(boundary) and all(fnmatch.fnmatchcase(part, pattern)
                                for part, pattern in zip(relative, boundary))):
                            return ("the directory mutation scope contains protected knowledge or "
                                    "projections; use explicit non-protected file paths or the KB command.")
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

    def git_operation(self, words, cwd, environment=None):
        index = 0
        while index < len(words) and words[index].startswith("-"):
            if words[index] == "-C" and index + 1 < len(words):
                cwd = cwd / words[index + 1]
            index += 2 if words[index] in {"-C", "-c", "--git-dir", "--work-tree"} else 1
        if index >= len(words):
            return None
        command, args = words[index], words[index + 1:]
        outputs = option_files(args, {"--output"})
        reason = self.shell_paths(outputs, "edit", cwd)
        if reason:
            return reason
        if command == "commit":
            return self.shell_paths(option_files(args, {"-F", "--file", "-t", "--template"}), "read", cwd)
        if command == "show":
            revisions = args[:args.index("--")] if "--" in args else args
            for word in revisions:
                if ":" in word and not word.startswith("-"):
                    reason = self.shell_paths([word.split(":", 1)[1]], "read", cwd)
                    if reason:
                        return reason
        if command in {"restore", "checkout", "rm", "mv"}:
            if "--staged" in args and "--worktree" not in args or "--cached" in args:
                return None
            return self.shell_paths([word for word in args if not word.startswith("-")], "edit", cwd)
        if command == "grep":
            try:
                files, scopes = git_grep_operands(args)
            except ValueError as error:
                return f"cannot inspect git grep operands: {error}; use literal supported arguments."
            return (self.shell_paths(files, "read", cwd)
                    or self.search_scopes(scopes, cwd))
        if command == "diff" and "--no-index" in args:
            return self.shell_paths([word for word in args if not word.startswith("-")], "read", cwd)
        if self.git_passes(words):
            return None
        return self.shell_paths([part for word in args for part in candidates(word)], "unknown", cwd)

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
                files += words[index + 1:index + 2]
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
            if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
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
            if isinstance(node, ast.Call) and call_name(node.func).split(".")[-1] == "open" and node.args:
                return path(node.args[0], visited)
            if isinstance(node, ast.Call) and call_name(node.func).split(".")[-1] == "Path" and node.args:
                # Path joins all of its arguments.
                parts = [path(arg, visited) for arg in node.args]
                return None if None in parts else str(Path(*parts))
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
                left, right = path(node.left, visited), path(node.right, visited)
                if left is not None and right is not None:
                    return str(Path(left) / right) if isinstance(node.op, ast.Div) else left + right
            return None

        protected = (any(self.shell_paths(candidates(value), "unknown", cwd) for value in extra_refs)
                     or any(self.shell_paths(candidates(node.value), "unknown", cwd)
                            for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)))
        imports = {alias.asname or alias.name.split(".")[0] for node in ast.walk(tree)
                   if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
        if protected:
            allowed = {"pathlib", "json", "tomllib", "hashlib", "datetime", "re", "sys", "os", "csv"}
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    return "cannot inspect custom Python operations on protected references; use the KB command."
                if isinstance(node, ast.Assign) and any(isinstance(target, ast.Attribute) for target in node.targets):
                    return "cannot inspect rebound Python operations on protected references; use the KB command."
                # A namespace such as `sys.modules[...].__dict__` rebinds a
                # name without a binding form.
                if (isinstance(node, ast.Attribute) and (node.attr.startswith("__") or node.attr == "modules")
                        or isinstance(node, ast.Name) and node.id.startswith("__")):
                    return "cannot inspect Python namespace access on protected references; use the KB command."
                if isinstance(node, ast.Import) and any(alias.name.split(".")[0] not in allowed for alias in node.names):
                    return "cannot inspect external Python operations on protected references; use the KB command."
                if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] not in allowed:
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
                values = [value for name, value in assignments if name == node.id
                          and (value.lineno, value.col_offset) < (node.lineno, node.col_offset)]
                return bool(values) and all(id(value) not in visited and
                    data(value, (*visited, id(value))) for value in values)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                name = call_name(node.func)
                if name.split(".")[0] in {"json", "tomllib", "hashlib", "datetime", "re"}:
                    return True
                if node.func.attr == "read_text" and path(node.func.value) is not None:
                    return True
                return data(node.func.value, visited) and node.func.attr in {
                    "split", "rsplit", "strip", "partition", "replace", "decode", "encode", "get"}
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"str", "bytes", "repr"}:
                return node.func.id not in bindings and node.func.id not in imports
            return False
        readers = {"read_text", "read_bytes", "read", "readline", "readlines", "glob", "rglob", "iterdir"}
        writers = {"write_text", "write_bytes", "write", "unlink", "rename", "replace", "touch", "mkdir"}
        safe = {"print", "str", "bytes", "len", "any", "all", "sorted", "list", "dict", "tuple", "set",
                "SystemExit", "ValueError", "RuntimeError", "AssertionError",
                "enumerate", "range", "zip", "int", "bool", "isinstance", "split", "rsplit", "strip",
                "lstrip", "rstrip", "startswith", "endswith", "partition", "rpartition", "replace",
                "load", "loads", "dumps", "dump", "sha256", "hexdigest", "encode", "decode", "join",
                "get", "items", "keys", "values", "append", "now", "isoformat",
                # csv reads and writes only the file objects that open() checks.
                "reader", "writer", "DictReader", "DictWriter", "writerow", "writerows"}
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            name = call_name(call.func).split(".")[-1]
            value, mode = None, "read"
            if protected and isinstance(call.func, ast.Name) and name in safe and stores[name]:
                return "cannot inspect a rebound Python operation on protected references; use the KB command."
            if name == "Path":
                value = path(call) if call.args else None
            elif name == "open":
                method = isinstance(call.func, ast.Attribute)
                value = path(call.func.value) if method else path(call.args[0]) if call.args else None
                position = 0 if method else 1
                flags = next((path(item.value) for item in call.keywords if item.arg == "mode"),
                             path(call.args[position]) if len(call.args) > position else "r")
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
            return "show" in self.git or "--stat" in words[index:] and "show --stat" in self.git
        return subcommand in self.git


def knowledge(relative):
    """The commands that answer a file under kb/."""
    parts = relative.split("/")
    if relative == "kb/names.csv":
        return ("ask `uv run kb show <layout>:<address>` or `uv run kb show <name>` for a "
                "generated name, and `uv run kb log <ref>` for its former names.")
    if len(parts) == 3 and parts[2].endswith(".toml"):
        ref = f"{parts[2][:-len('.toml')]}/{parts[1]}"
        return f"ask `uv run kb show {ref}` or `uv run kb raw {ref}`."
    return "ask `uv run kb show <ref>`, `uv run kb raw <ref>`, or `uv run kb find <words>`."


def _assignment(word):
    name, sep, _ = word.partition("=")
    return bool(sep) and name.isidentifier()


def executed(words, executables=None):
    words = _unwrap(words)
    if words and executables is not None:
        executables.append(words[0])
    if words and os.path.basename(words[0]) == "uv" and words[1:2] == ["run"]:
        words = _uv_run(words[2:])
        if words and executables is not None:
            executables.append(words[0])
    return words


def shell_value(word, variables):
    value = re.sub(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))",
                   lambda match: variables.get(match.group(1) or match.group(2), match.group()), word)
    return word if value == word else ShellWord(value, brace=getattr(word, "brace", False))


def option_files(words, options):
    found, index = [], 0
    while index < len(words):
        word = words[index]
        index += 1
        if word == "--":
            break
        if word in options and index < len(words):
            found.append(words[index])
            index += 1
        else:
            for option in options:
                if word.startswith(option + "="):
                    found.append(word[len(option) + 1:])
                    break
                if len(option) == 2 and word.startswith(option) and len(word) > 2:
                    found.append(word[2:])
                    break
    return found


def api_files(words):
    """The files that `gh api` reads: --input and the @file values of -F."""
    files = option_files(words, {"--input"})
    for field in option_files(words, {"-F", "--field"}):
        name, separator, value = field.partition("=")
        if not separator or re.search(r"[$`]", name) or re.match(r"[$`]", value):
            # An unknown name or value may expand to a @file value.
            files.append(field)
        elif value.startswith("@"):
            files.append(value[1:])
    return files


def xargs_command(words):
    """Only direct xargs commands, with an optional option terminator.

    Option-bearing, file-list, replacement and wrapper forms have no bounded
    filesystem contract. The no-command form invokes echo, as xargs(1) states.
    """
    if words[:1] == ["--"]:
        return words[1:] or ["echo"]
    if words and words[0].startswith("-"):
        raise ValueError("option-bearing xargs forms are unsupported")
    return words or ["echo"]


def redirections(words):
    kept, found, index = [], [], 0
    while index < len(words):
        word = words[index]
        if getattr(word, "operator", False) and word in {"<", ">", ">>", "<>", ">&", "<&", "&>", "&>>", "<<", "<<<"}:
            if index + 1 >= len(words):
                found.append((word, "$uninspectable_redirect"))
                break
            if kept and kept[-1].isdigit():
                kept.pop()
            if word != "<<":
                found.append((word, words[index + 1]))
            index += 2
        else:
            kept.append(word)
            index += 1
    return kept, found


def messaging_script(value):
    path = Path(value).expanduser().resolve()
    return any(path == Path.home() / root / "skills/codex-messaging/scripts/sessions.py"
               for root in (".codex", ".agents"))


def call_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return call_name(node.value) + "." + node.attr
    return ""


def diagnostic_options(args, *, flags=(), data=(), files=(), optional=None,
                       positional="files", plus=False, file_prefixes=None, terminals=(),
                       recorded=None, literal_data=False, options_first=False, positionals=None,
                       attached_only=()):
    """File operands of a closed option grammar, including short clusters.

    Optional values are consumed only when their finite lexical form matches.
    An unsupported option never receives a general data exemption.
    """
    optional = optional or {}
    paths, index, options, positional_seen = [], 0, True, False
    while index < len(args):
        word = args[index]
        index += 1
        if options and word == "--":
            if options_first and positional_seen:
                raise ValueError("option terminator follows a filename")
            options = False
            continue
        if options and word.startswith(("-", "+") if plus else ("-",)) and word != "-":
            if options_first and positional_seen:
                raise ValueError("options must precede filenames")
            if word.startswith("--"):
                option, separator, value = word.partition("=")
                parts = [(option, value if separator else None)]
            else:
                parts = []
                offset = 1
                while offset < len(word):
                    option = word[0] + word[offset]
                    offset += 1
                    value = None
                    if option in data or option in files or option in optional or option in terminals:
                        value = word[offset:] or None
                    parts.append((option, value))
                    if value is not None:
                        break
            for option, value in parts:
                if value is not None:
                    value = ShellWord(value, **{key: getattr(word, key, False)
                        for key in ("parameter", "expansion", "brace", "wildcard")})
                if option in flags:
                    if value is not None:
                        raise ValueError(f"{option} takes no value")
                elif option in data or option in files or option in terminals:
                    if value is None:
                        if index == len(args):
                            raise ValueError(f"{option} requires a value")
                        value = args[index]
                        index += 1
                    if option in data and literal_data and any(getattr(value, key, False)
                            for key in ("parameter", "expansion", "brace", "wildcard")):
                        raise ValueError(f"{option} requires literal data")
                    if option in terminals:
                        # BSD pgrep and ps probe device names; procps ps
                        # also stats absolute paths. Lists and /dev-relative
                        # traversal must not hide a protected device path.
                        for name in value.split(","):
                            paths.extend([name] if os.path.isabs(name) else
                                         [prefix + name for prefix in
                                          ("/dev/", "/dev/pts/", "/dev/tty", "/dev/pty")])
                    if option in files:
                        prefixes = (file_prefixes or {}).get(option, "")
                        if value[:1] in prefixes and value[1:]:
                            paths.append(value[1:])
                        paths.append(value)
                elif option in optional:
                    pattern = optional[option]
                    if (value is None and option not in attached_only and index < len(args)
                            and re.fullmatch(pattern, args[index])):
                        value = args[index]
                        index += 1
                    if value is not None and not re.fullmatch(pattern, value):
                        raise ValueError(f"unsupported {option} value")
                else:
                    raise ValueError(f"unsupported option {option}")
                if recorded is not None:
                    recorded.append((option, value))
        elif positional in {"files", "data"}:
            if positional == "files":
                paths.append(word)
            if positionals is not None:
                positionals.append(word)
            positional_seen = True
        elif positional == "none":
            raise ValueError("unexpected positional argument")
        elif positional == "ps" and not re.fullmatch(r"[0-9,]+|[aAcdeEfghHjlLmnrSTuvwxXyZ]+", word):
            raise ValueError("unsupported ps selector")
    return paths


def filesystem_profiles():
    """Finite CLI subsets from the installed macOS 27.2 manual pages.

    Unlisted options, abbreviations and indirect modes receive no exemption.
    Mutating commands conservatively check their source operands as edits too.
    """
    def contract(mode, flags="", data="", files=(), long_flags=(), long_data=()):
        return dict(mode=mode, flags={*("-" + char for char in flags), *long_flags},
                    data={*("-" + char for char in data), *long_data}, files=set(files))

    return {
        "cat": contract("read", "belnstuv"),
        "head": contract("read", data="nc", long_data={"--lines", "--bytes"}),
        "tail": contract("read", "Ffrqv", "bcn"),
        "cut": contract("read", "nsw", "bcdf"),
        "sort": contract("read", "bcCdfghiRMmnrsuVz", "kSt",
                         {"-o", "--output", "-T", "--temporary-directory"},
                         {"--help", "--version"}),
        "wc": contract("read", "Lclmw"),
        # Recursive/dereferencing and cross-dialect valued flags stay absent.
        "ls": contract("read", "@ABCFGHOPSUWabcdefghiklmnopqrstuvxy1%,"),
        "find": dict(mode="read", flags={"-print"}, files=set(),
                     data={"-name", "-iname", "-path", "-type", "-maxdepth", "-mindepth"}),
        # Logging, key files, tags and startup commands are not in the subset.
        "less": contract("read", "cCeEfFgGiIJmMnNqQrRsSuUVwWX~",
                         long_flags={"--help", "--version"}),
        "more": contract("read"),
        "od": contract("read", "aBbcDdeFfHhIiLlOosvXx", "AjNt"),
        "xxd": contract("read", "abCdeEhipruv", "cglnosR"),
        "strings": contract("read", "ao", "nt"),
        "cmp": contract("read", "bhlsxz", "in", long_flags={"--print-bytes", "--verbose",
                         "--silent", "--quiet"}, long_data={"--ignore-initial", "--bytes"}),
        "diff": contract("read", "aBbcdefinpqTtuwy", "ACDFILUWx", {"-X", "--exclude-from"},
                         {"--brief", "--ed", "--forward-ed", "--expand-tabs", "--ignore-all-space",
                          "--ignore-case", "--ignore-space-change", "--ignore-blank-lines",
                          "--initial-tab", "--minimal", "--no-dereference", "--normal", "--rcs",
                          "--show-c-function", "--strip-trailing-cr", "--text", "--side-by-side"},
                         {"--algorithm", "--ifdef", "--ignore-matching-lines", "--show-function-line",
                          "--label", "--tabsize", "--width"}),
        "cp": contract("edit", "acfinpPHLNRsvXxl"),
        "mv": contract("edit", "finhv"),
        "rm": contract("edit", "dfiIRrvWx"),
        "tee": contract("edit", "ai"),
        "touch": contract("edit", "achm", "Adt", {"-r"}),
        "truncate": contract("edit", "c", "s", {"-r"}),
        "install": contract("edit", "CcdpUv", "mog"),
    }


PAGER_ENV = ("LESS", "MORE", "LESSOPEN", "LESSCLOSE", "LESSKEY", "LESSKEY_SYSTEM",
             "LESSKEYIN", "LESSKEYIN_SYSTEM", "LESSKEY_CONTENT", "LESSHISTFILE", "LESS_IS_MORE")


def find_paths(args, profile):
    """Starting paths and metadata-only predicates from the installed find(1)."""
    args = list(args[1:] if args[:1] == ["--"] else args)
    paths, index = [], 0
    while index < len(args) and not args[index].startswith("-") and args[index] not in {"!", "(", ")"}:
        paths.append(args[index])
        index += 1
    if not paths:
        raise ValueError("find requires explicit starting paths; prefix dash names with ./")
    while index < len(args):
        option, index = args[index], index + 1
        if option in profile["flags"]:
            continue
        if option not in profile["data"] or index == len(args):
            raise ValueError(f"unsupported or incomplete find predicate {option}")
        value, index = args[index], index + 1
        if any(getattr(value, key, False) for key in ("parameter", "expansion", "brace", "wildcard")):
            raise ValueError("find predicates require literal data; quote patterns")
        if option in {"-maxdepth", "-mindepth"} and not re.fullmatch(r"[0-9]+", value):
            raise ValueError("find depth requires a nonnegative integer")
        if option == "-type" and value not in set("bcdflps"):
            raise ValueError("unsupported find file type")
    return paths


def _is_dot_dir(path):
    """Whether a path ends in a dot or root directory component."""
    return path in {".", "..", "/"} or path.endswith(("/.", "/.."))


def filesystem_operations(words, variables, cwd, environment=None):
    """Explicit file checks for a supported filesystem command, or None.

    Sources, references and destinations retain path checks. Only confirmed
    data positions receive exemptions. Directory mutations (`rm -r/-R/-d`,
    `mv`, and `cp -R/-a`) require protected edit-scope checks; dereferencing
    recursive copies (`cp -RL`/`-r`) and indirect modes remain refused.
    """
    program = os.path.basename(shell_value(words[0], variables))
    profile = filesystem_profiles().get(program)
    if profile is None:
        return None
    environment = variables if environment is None else environment
    if program in {"less", "more"}:
        configured = next((name for name in PAGER_ENV if environment.get(name)), None)
        if configured:
            raise ValueError(f"pager configuration via {configured}")
    resolved = []
    for word in words:
        value = shell_value(word, variables)
        if getattr(word, "expansion", False):
            raise ValueError("command substitution in a filesystem argument")
        if getattr(word, "parameter", False) and (
                re.search(r"[$`\s*?\[{}]", value) or value == word):
            raise ValueError("unresolved or splitting variable expansion")
        if value.startswith("@"):
            raise ValueError("response-file syntax")
        resolved.append(value)
    mode = profile.pop("mode")
    if program == "find":
        return [(mode, find_paths(resolved[1:], profile))]
    seen = []
    args = resolved[1:]
    # These manuals document the initial legacy -number spelling.
    if program in {"strings", "head", "tail"} and args and re.fullmatch(r"-[0-9]+", args[0]):
        args = args[1:]
    if program == "xxd":
        # xxd's lazy option parser does not have getopt short clusters.
        # Accept separate canonical short options and their next-word values.
        value_next, terminated = False, False
        for value in args:
            if value_next:
                value_next = False
            elif value == "--":
                terminated = True
            elif not terminated and value.startswith("-") and value != "-":
                if len(value) != 2:
                    raise ValueError("xxd requires separate canonical short options")
                value_next = value in profile["data"]
    paths = diagnostic_options(args, recorded=seen, literal_data=True, options_first=True, **profile)
    if program not in {"cat", "xxd"} and "-" in paths:
        raise ValueError("ambiguous '-' file operand; use an explicit filename")
    operations = [(mode, paths)]
    if program == "ls" and not paths:
        operations.append(("read", [str(cwd)]))
    if program == "sort":
        operations.append(("edit", [value for option, value in seen if option in profile["files"]]))
        if environment.get("TMPDIR"):
            operations.append(("edit", [environment["TMPDIR"]]))
    if program == "xxd":
        if len(paths) > 2:
            raise ValueError("xxd accepts at most an input and output file")
        operations.append(("edit", paths[1:]))
    if program in {"less", "more"} and any(path.startswith("+") for path in paths):
        raise ValueError("pager startup command")
    if program == "strings" and any("(" in path or ")" in path for path in paths):
        raise ValueError("archive-member syntax")
    if program == "diff" and any((cwd / path).is_dir() for path in paths):
        raise ValueError("diff requires individual files; directory comparisons are unsupported")
    if program == "rm":
        if any(option in {"-d", "-R", "-r"} for option, _ in seen) or any(
                (cwd / os.path.expanduser(path)).is_dir() for path in paths):
            operations.append(("edit_scope", paths))
    if program in {"cp", "mv", "install"}:
        mkdir = program == "install" and any(option == "-d" for option, _ in seen)
        if not mkdir:
            if len(paths) < 2:
                raise ValueError(f"{program} requires sources and a destination")
            sources, target = paths[:-1], paths[-1]
            if any(glob.has_magic(path) or getattr(path, "brace", False) for path in sources):
                raise ValueError("copy/move/install requires literal sources")
            recursive = program == "cp" and any(option in {"-R", "-a"} for option, _ in seen)
            if recursive and any(option == "-L" for option, _ in seen):
                raise ValueError("recursive cp with -L is unsupported")
            dir_sources = [path for path in sources if (cwd / os.path.expanduser(path)).is_dir()]
            if dir_sources and (program == "install" or (program == "cp" and not recursive)):
                raise ValueError(f"{program} requires literal non-directory sources")
            target_is_dir = ((cwd / os.path.expanduser(target)).is_dir()
                             or target.endswith("/") or len(sources) > 1)
            no_follow_target = program == "mv" and any(option == "-h" for option, _ in seen)
            if target_is_dir:
                constructed = [
                    str(Path(target) / Path(source).name)
                    for source in sources
                    if not (_is_dot_dir(source) or (program == "cp" and source.endswith("/")))
                ]
                if constructed:
                    operations.append(("edit", constructed))
            if program == "mv" or recursive:
                scope_paths = list(sources)
                copy_pairs = []
                for source in sources:
                    contents_only = program == "cp" and (source.endswith("/") or _is_dot_dir(source))
                    if contents_only or _is_dot_dir(source) or not target_is_dir:
                        dest = target
                    elif no_follow_target:
                        scope_paths.append(target)
                        dest = str(Path(target) / Path(source).name)
                    else:
                        dest = str(Path(target) / Path(source).name)
                    scope_paths.append(dest)
                    if recursive:
                        copy_pairs.append((source, dest))
                operations.append(("edit_scope", scope_paths))
                if copy_pairs:
                    operations.append(("copy_dir", copy_pairs))
    return operations


def process_diagnostic_options(program):
    """Closed process-tool grammars shared with the long-option safety check.

    Accepted data/flag names must not abbreviate a file option on another
    supported version. In procps-ng 3.3.17 and 4.0.4, --pid abbreviates
    --pidfile; its value therefore keeps file checks on every version.
    """
    if program in {"pgrep", "pkill"}:
        flags = {*("-" + char for char in "aAcfhHiIlLmnoqvVwx"),
                 "--list-full", "--ignore-ancestors", "--count", "--full", "--ignore-case",
                 "--list-name", "--logpidfile", "--newest", "--oldest", "--inverse",
                 "--lightweight", "--exact", "--require-handler", "--mrelease",
                 "--help", "--version"}
        data = {*("-" + char for char in "dGgOPpsuU"), "--delimiter", "--group",
                "--pgroup", "--older", "--parent", "--session",
                "--euid", "--uid", "--signal", "--queue", "--ns", "--nslist",
                "--cgroup", "--env"}
        if program == "pkill":
            flags |= {"-e", "--echo"}
        else:
            data |= {"-r", "--runstates"}
        return dict(flags=flags, data=data, files={"-F", "--pidfile", "--pid"},
                    terminals={"-t", "--terminal"}, positional="data")
    if program == "ps":
        return dict(
            # -C and -M have different value contracts across ps dialects.
            flags={*("-" + char for char in "AacdeEfhHjlLmrSTvwxXyZ"),
                   "--deselect", "--forest", "--headers", "--no-headers", "--no-heading",
                   "--context", "--threads", "--help", "--version"},
            data={*("-" + char for char in "GgOopUu"), "--pid", "--ppid", "--sid",
                  "--group", "--Group", "--user", "--User", "--format", "--sort",
                  "--cols", "--columns", "--rows", "--lines", "--quick-pid"},
            files={"-n", "-N", "--namelist"}, terminals={"-t", "--tty"}, positional="ps")
    return None


def diagnostic_files(words):
    """Explicit file accesses of supported process diagnostics, or None.

    This is an operand contract, not authorization to signal a process or
    access a Docker daemon. Shell execution is checked by the caller first.
    """
    program, args = os.path.basename(words[0]), words[1:]
    if program not in {"pgrep", "pkill", "ps", "lsof", "docker"}:
        return None
    if program == "docker":
        # Persistent Docker options can precede or follow the subcommand.
        root_flags = {"-D", "--debug", "--tls", "--tlsverify"}
        root_data = {"-c", "--context", "-H", "--host", "-l", "--log-level"}
        root_files = {"--config", "--tlscacert", "--tlscert", "--tlskey"}
        index = 0
        while index < len(args) and args[index].startswith("-"):
            option = args[index].split("=", 1)[0]
            if option in root_data | root_files and "=" not in args[index]:
                index += 2
            elif option in root_flags | root_data | root_files:
                index += 1
            else:
                # Other Docker commands retain the general file checks.
                return None
        command = args[index:index + 1]
        length = 1
        if command == ["container"]:
            command, length = args[index + 1:index + 2], 2
        if command not in (["ps"], ["ls"], ["stats"]):
            return None
        if command == ["ls"] and length != 2:
            return None
    # A data exemption must not hide shell pathname expansion or an unknown
    # parameter that could introduce an option with a file value.
    if any(getattr(word, "parameter", False) or getattr(word, "expansion", False)
           or getattr(word, "brace", False) or getattr(word, "wildcard", False)
           for word in words):
        raise ValueError("dynamic arguments or pathname expansion")
    if program in {"pgrep", "pkill"}:
        if program == "pkill" and args and re.fullmatch(
                r"-(?:[0-9]+|(?:SIG)?(?:HUP|INT|QUIT|KILL|TERM|STOP|CONT|USR1|USR2))", args[0]):
            args = args[1:]
    profile = process_diagnostic_options(program)
    if profile is not None:
        return diagnostic_options(args, **profile)
    if program == "lsof":
        return diagnostic_options(args,
            flags={*(prefix + char for prefix in "-+" for char in "?abCEhHlnNOPQRtUvVwX")},
            data={*(prefix + char for prefix in "-+" for char in "cdpu")},
            files={"+d", "+D", "-D", "-A", "-k", "-m", "+m", "-e", "+e"},
            optional={"-F": r"[a-zA-Z0-9]+", "-i": r"[46]?(?:TCP|UDP)?(?:[@:][^/\s]+)?",
                      "-g": r"\^?[0-9,]+", "-L": r"[0-9]+", "+L": r"[0-9]+",
                      "-o": r"[0-9]+", "-r": r"[0-9]+", "+r": r"[0-9]+",
                      "-s": r"(?:TCP|UDP):[A-Z,^]+", "-S": r"[0-9]+", "-T": r"[qsfw]+"},
            # -D selects a cache function followed by an optional filename.
            # Its read and update forms remain protected, also in clusters.
            plus=True, file_prefixes={"-D": "bru"})
    flags = root_flags | {"-a", "--all", "--no-trunc"}
    data = root_data | {"--format"}
    if command == ["stats"]:
        flags |= {"--no-stream"}
        positional = "data"
    else:
        flags |= {"-q", "--quiet", "-s", "--size", "--latest"}
        data |= {"-f", "--filter", "-n", "--last"}
        flags.add("-l")
        data.discard("-l")
        positional = "none"
    # Parse the root prefix separately so its -l log level keeps its meaning.
    return (diagnostic_options(args[:index], flags=root_flags, data=root_data,
                               files=root_files, positional="none")
            + diagnostic_options(args[index + length:], flags=flags, data=data,
                                 files=root_files, positional=positional))


def file_operands(words, environment=None):
    program = os.path.basename(words[0])
    if program in SEARCHERS:
        files, scopes = search_operands(words, environment)
        return "read", files, scopes
    # Unknown utilities have no data or option exemptions: BSD utilities may
    # treat any dash-prefixed word as a file after their option boundary.
    return "unknown", [part for word in words
                       for part in candidates(shell_value(word, environment or {}))], []


def link_targets(args, cwd):
    """The paths that `ln` links to: a relative target resolves against the
    directory of its link, not against the working directory."""
    directory, values, index, done = None, [], 0, False
    while index < len(args):
        word = args[index]
        index += 1
        # After `--` every word is an operand, also one that starts with `-`.
        if done or not word.startswith("-"):
            values.append(word)
        elif word == "--":
            done = True
        elif word in {"-t", "--target-directory"} and index < len(args):
            directory = args[index]
            index += 1
        elif word.startswith("--target-directory="):
            directory = word.split("=", 1)[1]
    if directory is None and len(values) > 1:
        link, values = values[-1], values[:-1]
        directory = link if link.endswith("/") or (cwd / link).is_dir() else os.path.dirname(link)
    base = cwd / os.path.expanduser(directory or ".")
    return [value if os.path.isabs(value) else str(base / value) for value in values]


def editor_inputs(words):
    """Closed sed/awk option subsets from the installed manual pages.

    A positional program closes option parsing. An explicit terminator keeps
    later words as filenames; BSD sed may also open the terminator itself.
    In-place edits accept an empty backup suffix only.
    """
    sed = os.path.basename(words[0]) == "sed"
    flags = set("EHalnru") if sed else set()
    values = set("efiI") if sed else set("Fvf")
    files, sources, script, index = [], [], False, 1
    positional_script, inputs, terminated, mode = False, False, False, "read"
    while index < len(words):
        word = words[index]
        index += 1
        if not terminated and not inputs and word == "--":
            if script:
                files.append(word)
            terminated = True
            continue
        if terminated:
            if script:
                files.append(word)
            else:
                if any(getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard")):
                    raise ValueError("the editor program must be literal")
                sources.append(word)
                script = True
            continue
        if word.startswith("-") and word != "-":
            if positional_script or inputs:
                raise ValueError("editor options must precede the positional program and input files")
            rest = word[1:]
            while rest:
                option, rest = rest[0], rest[1:]
                if option in flags:
                    continue
                if option not in values:
                    raise ValueError(f"unsupported editor option -{option}")
                if rest:
                    value = ShellWord(rest, **{key: getattr(word, key, False)
                        for key in ("parameter", "expansion", "brace", "wildcard")})
                elif index < len(words):
                    value, index = words[index], index + 1
                else:
                    raise ValueError(f"-{option} requires a value")
                rest = ""
                if option == "f":
                    files.append(value)
                    script = True
                else:
                    if any(getattr(value, key, False) for key in ("parameter", "expansion", "brace", "wildcard")):
                        raise ValueError("editor options require literal data")
                    if option == "e":
                        sources.append(value)
                        script = True
                    elif option in {"i", "I"}:
                        if value:
                            raise ValueError("editor backup suffixes are unsupported")
                        mode = "edit"
        elif not script:
            if any(getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard")):
                raise ValueError("the editor program must be literal")
            sources.append(word)
            script, positional_script = True, True
        else:
            files.append(word)
            inputs = True
    if not script:
        raise ValueError("an editor program is required")
    return mode, files, sources


def editor_file_actions(source, program):
    """Finite embedded I/O forms; ordinary formatting text has no file operands."""
    if program != "sed":
        return bool(re.search(r">|\b(?:getline|system)\b|@(?:include|load)\b", source))
    for command in re.split(r"[;\n]", source):
        match = re.match(r"\s*(?:[\d$,!]+|/[^/]*/)?\s*s([^\w\s])", command)
        if match:
            # Skip the two delimited data fields; only flags can add I/O.
            fields = re.split(r"(?<!\\)" + re.escape(match[1]), command[match.end():], maxsplit=2)
            if len(fields) == 3 and re.fullmatch(r"[gpiImM\d\s]*", fields[2]):
                continue
        # Unrecognized programs keep the conservative check of explicit paths.
        return True
    return False


def _wrapped(words):
    """The words after one leading reserved word or wrapper and the values of
    the wrapper options, or None when the command starts with neither."""
    if words and words[0] in KEYWORDS:
        return list(words[1:]), []
    if not words or words[0] not in WRAPPERS:
        return None
    takes_value, rest, values = WRAPPERS[words[0]], list(words[1:]), []
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        if option == "--":
            break
        # A value follows as the next word, after `=` of a long option, or
        # attached to a short option.
        name, value = option, None
        if option.startswith("--") and "=" in option:
            name, value = option.split("=", 1)
        elif not option.startswith("--") and option[:2] in takes_value and len(option) > 2:
            name, value = option[:2], option[2:]
        if name not in takes_value:
            continue
        if value is None:
            if not rest:
                break
            value = rest.pop(0)
        if name in {"-S", "--split-string"}:
            rest = [*value.split(), *rest]
        else:
            values.append(value)
    if words[0] == "timeout" and rest:
        rest.pop(0)
    return rest, values


def _unwrap(words):
    """The words of a simple command after its assignments and wrappers."""
    while words:
        if _assignment(words[0]):
            words = words[1:]
        elif (unwrapped := _wrapped(words)) is not None:
            words = unwrapped[0]
        else:
            break
    return words


def _uv_run(words):
    """The command that `uv run` runs, after its options."""
    while words and words[0].startswith("-"):
        words = words[2:] if words[0] in UV_VALUES else words[1:]
    return words


def search_profile(program):
    """Literal search subsets of the installed grep(1) and rg --help.

    File values and pattern values share cluster parsing, but only patterns
    are data. External preprocessors and link-following modes stay absent.
    """
    files = {"-f", "--file"}
    data = {"-e", "--regexp", "-A", "-B", "-C", "-m", "--after-context",
            "--before-context", "--context", "--max-count"}
    if program in {"grep", "egrep", "fgrep"}:
        flags = set("abcEFGHhIiLlnoOpqRrsvwxyUuVz")
        long_flags = {"--text", "--byte-offset", "--count", "--extended-regexp",
                      "--fixed-strings", "--basic-regexp", "--no-filename", "--ignore-case",
                      "--files-without-match", "--files-with-matches", "--line-buffered",
                      "--line-number", "--only-matching", "--quiet", "--silent", "--recursive",
                      "--no-messages", "--binary", "--version", "--invert-match",
                      "--word-regexp", "--line-regexp", "--null-data"}
        data |= {"-D", "-d", "--binary-files", "--devices", "--directories", "--exclude",
                 "--exclude-dir", "--include", "--include-dir", "--label"}
    elif program == "rg":
        flags = set("sFivxUPSawbnNI0opqHclhV.")
        long_flags = {"--case-sensitive", "--fixed-strings", "--ignore-case", "--invert-match",
                      "--line-regexp", "--multiline", "--pcre2", "--smart-case", "--text",
                      "--word-regexp", "--byte-offset", "--line-number", "--no-line-number",
                      "--no-filename", "--null", "--only-matching", "--pretty", "--quiet",
                      "--with-filename", "--count", "--count-matches", "--files-with-matches",
                      "--files-without-match", "--json", "--stats", "--files", "--hidden",
                      "--no-config", "--help", "--version"}
        data |= {"-E", "-j", "-g", "-d", "-t", "-T", "-M", "-r", "--encoding", "--threads",
                 "--glob", "--iglob", "--max-depth", "--type", "--type-not", "--max-columns",
                 "--replace", "--engine", "--colors", "--color", "--sort", "--sortr",
                 "--path-separator", "--type-add", "--type-clear"}
        files.add("--ignore-file")
    else:
        return None
    optional = {} if program == "rg" else {"--color": "auto|always|never",
                                           "--colour": "auto|always|never"}
    return dict(flags={*("-" + char for char in flags), *long_flags}, data=data, files=files,
                optional=optional, attached_only=set(optional), options_first=program != "rg")


def search_operands(words, environment=None):
    """Read paths and recursive search scopes, preserving explicit patterns."""
    program = os.path.basename(words[0])
    profile = search_profile(program)
    if profile is None:
        # No documented pattern exemption for other search dialects.
        return [part for word in words[1:] for part in candidates(word)], []
    environment = os.environ if environment is None else environment
    control = "RIPGREP_CONFIG_PATH" if program == "rg" else "GREP_OPTIONS"
    if environment.get(control):
        raise ValueError(f"search configuration via {control}")
    args = []
    for word in words[1:]:
        if any(getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard")):
            raise ValueError("search arguments require literal words; quote patterns")
        args.append(word)
    seen, positionals = [], []
    paths = diagnostic_options(args, positional="data", positionals=positionals,
                               recorded=seen, literal_data=True, **profile)
    recursive = program != "rg" and any(
        option in {"-r", "-R", "--recursive"} or
        option in {"-d", "--directories"} and value == "recurse" for option, value in seen)
    pattern = any(option in {"-e", "--regexp", "-f", "--file", "--files"} for option, _ in seen)
    # An empty search scope defaults to cwd even with pattern files.
    inputs = (positionals if pattern else positionals[1:]) or ["."]
    return (paths, inputs) if recursive else (paths + inputs, [])


def git_grep_operands(args):
    """Pattern files and search scopes of the installed git-grep(1) subset.

    Options and explicit expressions precede revisions. Only -- introduces
    pathspecs; earlier operands may be revisions and cannot narrow the scope.
    """
    flags = {*("-" + char for char in "aIiwvhHEGPFnLlzocqprW"),
             "--text", "--ignore-case", "--word-regexp", "--invert-match", "--full-name",
             "--extended-regexp", "--basic-regexp", "--perl-regexp", "--fixed-strings",
             "--line-number", "--column", "--files-with-matches", "--files-without-match",
             "--null", "--only-matching", "--count", "--all-match", "--quiet", "--break",
             "--heading", "--show-function", "--function-context", "--cached", "--untracked",
             "--no-index", "--exclude-standard", "--no-exclude-standard", "--recursive",
             "--no-recursive", "--no-textconv", "--no-color", "--and", "--or", "--not"}
    data = {"-e", "-A", "-B", "-C", "-m", "--after-context", "--before-context", "--context",
            "--max-count", "--max-depth", "--threads"}
    files = {"-f"}
    optional = {"--color": "auto|always|never"}
    if any(any(getattr(word, key, False) for key in ("parameter", "expansion", "brace", "wildcard"))
           for word in args):
        raise ValueError("git grep requires literal arguments; quote patterns and pathspecs")
    prefix, index = [], 0
    while index < len(args):
        word = args[index]
        if word in {"(", ")"}:
            index += 1
            continue
        if word == "--" or not word.startswith("-") or word == "-":
            break
        prefix.append(word)
        index += 1
        if word.startswith("--"):
            option, separator, _ = word.partition("=")
            needs_value = option in data | files and not separator
        else:
            needs_value = False
            for offset, char in enumerate(word[1:], 2):
                if "-" + char in data | files:
                    needs_value = offset == len(word)
                    break
        if needs_value:
            if index == len(args):
                raise ValueError("missing git grep option value")
            prefix.append(args[index])
            index += 1
    seen = []
    paths = diagnostic_options(prefix, flags=flags, data=data, files=files, optional=optional,
                               attached_only=set(optional), recorded=seen, literal_data=True)
    explicit = any(option in {"-e", "-f"} for option, _ in seen)
    rest = args[index:]
    if not explicit:
        if not rest or rest[0] == "--":
            raise ValueError("git grep requires a pattern")
        rest = rest[1:]
    marker = rest.index("--") if "--" in rest else len(rest)
    revisions = rest[:marker]
    if any(not re.fullmatch(r"[A-Za-z0-9_./@~^{}+-]+", value) or value.startswith("-")
           for value in revisions):
        raise ValueError("unsupported revision/expression; use explicit -e patterns and -- pathspecs")
    scopes = rest[marker + 1:] if marker < len(rest) else []
    return paths, scopes or ["."]


def make_operands(words, cwd, root):
    """Repository correspondence exports keep their native runner input role.

    Other Make arguments retain conservative checks. Export values are single
    literal argv assignments, never recipe text or Make expressions.
    """
    args = words[1:]
    if any(word.startswith("-") for word in args):
        raise ValueError("Make options and alternate makefiles are unsupported")
    targets = [word for word in args if not _assignment(word)]
    native = (cwd.resolve() == root and targets and
              all(word in {"rom-correspondence", "census-homology"} for word in targets))
    kept = [words[0]]
    for word in args:
        key, separator, value = word.partition("=")
        if native and separator and key in {"CORRESPONDENCE_SOURCE_EXPORT", "CORRESPONDENCE_TARGET_EXPORT"}:
            if value.startswith("-"):
                raise ValueError(f"{key} must not start with '-' (prefix the directory with './')")
            if (any(getattr(word, name, False) for name in ("parameter", "expansion", "brace", "wildcard"))
                    or not re.fullmatch(r"[A-Za-z0-9_./-]+", value)):
                raise ValueError("correspondence exports require literal directory paths")
            # The trusted recipe consumes these directories as input. No
            # option, output variable or recipe override receives this role.
            continue
        kept.append(word)
    return kept


def commands(command):
    """Simple commands with their raw here-document bodies and quote state."""
    lines, bodies, kept = command.split("\n"), [], []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        kept.append(line)
        for match in HEREDOC.finditer(line):
            body = []
            while index < len(lines):
                text = lines[index]
                index += 1
                if (text.lstrip("\t") if match.group(1) else text) == match.group(3):
                    break
                body.append(text)
            bodies.append(("\n".join(body), bool(match.group(2))))
    found = _simple("\n".join(kept))
    if sum(getattr(word, "operator", False) and word == "<<" for words in found for word in words) != len(bodies):
        # A here-document marker inside quotes: every line is a command.
        found, bodies = _simple(command), []
    result = []
    for words in found:
        body = []
        for _ in range(sum(getattr(word, "operator", False) and word == "<<" for word in words)):
            if bodies:
                body.append(bodies.pop(0))
        result.append((words, body))
    return result


def literal_loops(items, budget=None):
    """Inspect each finite literal for-list; unknown iteration values stay unknown."""
    budget = [256] if budget is None else budget
    result, index = [], 0
    while index < len(items):
        words, documents = items[index]
        index += 1
        if len(words) < 2 or words[0] != "for" or not words[1].isidentifier():
            result.append((words, documents))
            continue
        body, depth, end = [], 1, index
        while end < len(items):
            nested, docs = items[end]
            if nested[:1] == ["do"]:
                piped = getattr(nested[0], "piped", False)
                nested = nested[1:]
                if nested:
                    nested[0].piped = piped
            end += 1
            if nested[:1] == ["for"]:
                depth += 1
            elif nested[:1] == ["done"]:
                depth -= 1
                if not depth:
                    break
            if nested:
                body.append((nested, docs))
        finite = (not depth and words[2:3] == ["in"] and not documents
                  and all(not re.search(r"[$`*?\[{}]", value) for value in words[3:]))
        if finite:
            for value in words[3:]:
                budget[0] -= 1
                if budget[0] < 0:
                    return [([ShellWord("__uninspectable_loop__"), "$loop_limit"], [])]
                result.append(([ShellWord(f"{words[1]}={value}")], []))
                result.extend(literal_loops(body, budget))
            index = end
        else:
            result.append((words, documents))
            result.append(([ShellWord(f"{words[1]}=$unknown_loop_value")], []))
            if not depth:
                result.extend(literal_loops(body, budget))
                index = end
    return result


class ShellWord(str):
    """A shell word: an operator, or a word with an active command
    substitution (`expansion`), parameter expansion (`parameter`) or
    unquoted brace (`brace`) or pathname wildcard (`wildcard`)."""

    def __new__(cls, value, *, operator=False, expansion=False, parameter=False, brace=False,
                wildcard=False):
        instance = super().__new__(cls, value)
        instance.operator, instance.expansion, instance.parameter = operator, expansion, parameter
        instance.brace = brace
        instance.wildcard = wildcard
        return instance


SHELL_OPERATOR = re.compile(r"&&|\|\||<<<|<<|&>>|&>|>>|<>|>&|<&|[();|&\n<>]")


def _substitution_end(text, start):
    """End of one balanced substitution; its contents remain shell source."""
    if text[start] == "`":
        index = start + 1
        while index < len(text):
            if text[index] == "\\":
                index += 2
            elif text[index] == "`":
                return index + 1
            else:
                index += 1
    else:
        depth, quote, index = 1, None, start + 2
        while index < len(text):
            char = text[index]
            if char == "\\" and quote != "'":
                index += 2
                continue
            if quote:
                if char == quote:
                    quote = None
            elif char in "'\"":
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if not depth:
                    return index + 1
            index += 1
    raise ValueError("unterminated command substitution")


def _shell_words(text):
    """POSIX quote removal retains operators and executable substitutions."""
    tokens, value, quote, started, expansion, parameter, index = [], "", None, False, False, False, 0
    brace, wildcard = False, False

    def word():
        nonlocal value, started, expansion, parameter, brace, wildcard
        if started:
            tokens.append(ShellWord(value, expansion=expansion, parameter=parameter, brace=brace,
                                    wildcard=wildcard))
        value, started, expansion, parameter, brace, wildcard = "", False, False, False, False, False

    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = None
            else:
                value += char
            index += 1
            continue
        if char == "\\":
            if index + 1 == len(text):
                raise ValueError("trailing escape")
            next_char = text[index + 1]
            if quote == '"' and next_char not in '$`"\\\n':
                value += char
                index += 1
                continue
            if next_char != "\n":
                value += next_char
                started = True
            index += 2
            continue
        if char == "`" or text.startswith("$(", index):
            end = _substitution_end(text, index)
            value += text[index:end]
            started, expansion, index = True, True, end
            continue
        if char == "$":
            # Unquoted and double-quoted parameters expand; single quotes
            # and escapes keep a literal `$`.
            parameter = True
        if quote == '"':
            if char == '"':
                quote = None
            else:
                value += char
            index += 1
            continue
        if char in "'\"":
            quote, started = char, True
            index += 1
            continue
        if char == "#" and not started:
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
            continue
        operator = SHELL_OPERATOR.match(text, index)
        if operator:
            word()
            tokens.append(ShellWord(operator.group(), operator=True))
            index = operator.end()
        elif char in " \t\r":
            word()
            index += 1
        else:
            value += char
            started = True
            brace = brace or char == "{"
            wildcard = wildcard or char in "*?["
            index += 1
    if quote:
        raise ValueError("unterminated quote")
    word()
    return tokens


def _simple(text):
    """Commands and subshell boundaries, without mistaking quoted data for operators."""
    found, words = [], []
    try:
        for token in _shell_words(text):
            if token.operator and token in {";", "&&", "||", "|", "&", "\n", "(", ")"}:
                if words:
                    words[0].piped = token == "|"
                    found.append(words)
                words = []
                if token in {"(", ")"}:
                    found.append([token])
            else:
                words.append(token)
    except ValueError:
        return [["__uninspectable_shell__", text]]
    if words:
        found.append(words)
    return found


def candidates(word):
    """The word and its path-like parts, such as the value of an option or a
    path in a quoted program."""
    found = dict.fromkeys([word, *PATHLIKE.findall(word)])
    if len(found) > EXPANSIONS:
        raise Overrun("too many possible file operands")
    for part in list(found):
        # An unknown short cluster has no declared value boundary. Check
        # every possible tail, including -cfFILE, with a finite budget.
        cluster = re.match(r"-[A-Za-z]+", part)
        if cluster:
            if cluster.end() > EXPANSIONS:
                raise Overrun("too many possible short-option file operands")
            for offset in range(2, cluster.end() + 1):
                found[part[offset:]] = None
        # @ may introduce an input file even inside an option value.
        for match in re.finditer("@", part):
            if len(found) >= EXPANSIONS:
                raise Overrun("too many possible file references")
            found[part[match.end():]] = None
    if len(found) > EXPANSIONS:
        raise Overrun("too many possible file operands")
    return [item for item in found if item]


def patch_files(command):
    """File operations of the apply_patch grammar, including rename targets."""
    if not isinstance(command, str):
        raise ValueError("patch command is not a string")
    lines = command.strip().splitlines()
    if len(lines) < 2 or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        raise ValueError("missing patch delimiters")
    changes, current = [], None
    for line in lines[1:-1]:
        match = re.fullmatch(r"\*\*\* (Add|Update|Delete) File: (.+)", line)
        if match:
            current = {"kind": match[1], "path": match[2], "body": []}
            changes.append(current)
        elif line.startswith("*** Move to: "):
            if current is None or current["kind"] != "Update" or "move" in current:
                raise ValueError("unexpected move target")
            current["move"] = line[len("*** Move to: "):]
            if not current["move"]:
                raise ValueError("empty move target")
        elif current is None or current["kind"] == "Delete":
            raise ValueError("unexpected patch body")
        elif current["kind"] == "Add" and not line.startswith("+"):
            raise ValueError("unexpected added-file line")
        elif current["kind"] == "Update" and not (
                not line or line[0] in " +-" or line == "@@" or line.startswith("@@ ") or
                line == "*** End of File"):
            raise ValueError("unexpected update line")
        else:
            current["body"].append(line)
    return changes


def _patch_index(lines, expected, start, eof=False):
    """Locate patch context, with the whitespace matching of apply_patch."""
    if not expected:
        return len(lines) if eof else start
    positions = range(start, len(lines) - len(expected) + 1)
    if eof:
        positions = [len(lines) - len(expected)]
    for normalize in (lambda line: line, str.rstrip, str.strip):
        wanted = [normalize(line) for line in expected]
        for index in positions:
            if index >= start and [normalize(line) for line in lines[
                    index:index + len(expected)]] == wanted:
                return index
    if eof:
        return _patch_index(lines, expected, start)
    raise ValueError("patch context does not match")


def patched_text(text, body):
    """Reconstruct an update for the marked-section check; never apply it."""
    lines, chunks, cursor, index = text.splitlines(), [], 0, 0
    while index < len(body):
        header = body[index]
        if header == "@@" or header.startswith("@@ "):
            index += 1
            if header.startswith("@@ "):
                cursor = _patch_index(lines, [header[3:]], cursor) + 1
        before, after, eof = [], [], False
        while index < len(body):
            line = body[index]
            if line == "@@" or line.startswith("@@ "):
                break
            index += 1
            if line == "*** End of File":
                eof = True
                break
            prefix, value = (line[0], line[1:]) if line else (" ", "")
            if prefix in " -":
                before.append(value)
            if prefix in " +":
                after.append(value)
        position = _patch_index(lines, before, cursor, eof)
        chunks.append((position, len(before), after))
        cursor = position + len(before)
    for position, count, after in reversed(chunks):
        lines[position:position + count] = after
    return "\n".join(lines) + "\n"


def is_antigravity(call):
    """Whether stdin uses the Antigravity camelCase PreToolUse envelope."""
    return isinstance(call, dict) and (
        isinstance(call.get("toolCall"), dict) or "conversationId" in call
    )


def denial(reason, *, antigravity=False):
    message = "kb guard: " + reason
    if antigravity:
        json.dump({"decision": "deny", "reason": message}, sys.stdout)
    else:
        json.dump({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": message}}, sys.stdout)
    return 0


def main():
    if sys.version_info < (3, 11):
        try:
            call = json.load(sys.stdin)
        except ValueError:
            call = {}
        return denial(
            "Python 3.11 or newer is required; restore the working tree's .venv interpreter.",
            antigravity=is_antigravity(call),
        )
    call = json.load(sys.stdin)
    antigravity = is_antigravity(call)
    raw_session = call.get("conversationId") if antigravity else call.get("session_id")
    mode = session_mode(ROOT, raw_session)
    if mode == "off" or (mode is None and os.environ.get("KB_GUARD", "").lower() == "off"):
        return 0
    if antigravity:
        tool_call = call.get("toolCall")
        if not isinstance(tool_call, dict):
            raise ValueError("missing toolCall in Antigravity hook input")
        tool = tool_call.get("name", "")
        arguments = tool_call.get("args") or {}
        workspaces = call.get("workspacePaths")
        cwd = call.get("cwd") or (workspaces[0] if isinstance(workspaces, list) and workspaces else None)
    else:
        tool = call.get("tool_name", "")
        arguments = call.get("tool_input") or {}
        cwd = call.get("cwd")
    try:
        reason = Guard(ROOT, cwd).decide(tool, arguments)
    except ModuleNotFoundError as error:
        if error.name == "tomllib":
            return denial(
                "Python 3.11 with tomllib is required; restore the working tree's .venv interpreter.",
                antigravity=antigravity,
            )
        raise
    if reason:
        session = session_key(raw_session)
        maintenance = (f"uv run kb guard off --session {session}" if session else
                       "KB_GUARD=off in the hook environment")
        return denial(f"{reason} ({maintenance} disables the guard for maintenance)",
                      antigravity=antigravity)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # A call that the guard cannot decide is denied: status 2 blocks it
        # and returns the reason. `KB_GUARD=off` in the hook environment
        # disables a broken guard for maintenance.
        print(f"kb guard: cannot decide the call ({type(error).__name__}: {error}); "
              "KB_GUARD=off in the hook environment disables the guard for maintenance.",
              file=sys.stderr)
        sys.exit(2)
