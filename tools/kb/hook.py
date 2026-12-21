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

import glob  # noqa: F401
import hashlib
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

_HOOK_DIR = str(Path(__file__).resolve().parent)
if _HOOK_DIR not in sys.path:
    sys.path.insert(0, _HOOK_DIR)

from _hook_bash import DIRECTORY, INTERPRETER, RUNNERS, _GuardBashMixin  # noqa: E402, F401
from _hook_commands import (  # noqa: E402, F401
    PAGER_ENV,
    SEARCHERS,
    _is_dot_dir,
    diagnostic_files,
    diagnostic_options,
    editor_file_actions,
    editor_inputs,
    file_operands,
    filesystem_operations,
    filesystem_profiles,
    find_paths,
    git_grep_operands,
    link_targets,
    make_operands,
    process_diagnostic_options,
    search_operands,
    search_profile,
)
from _hook_lang import JQ_DATA, JQ_FILES, JQ_MODULES, _GuardLangMixin  # noqa: E402, F401
from _hook_shell import (  # noqa: E402, F401
    BRACES,
    DYNAMIC,
    EXPANSIONS,
    HEREDOC,
    KEYWORDS,
    PATHLIKE,
    SEQUENCE,
    SHELL_OPERATOR,
    UV_VALUES,
    WRAPPERS,
    Overrun,
    ShellWord,
    _assignment,
    _patch_index,
    _shell_words,
    _simple,
    _substitution_end,
    _unwrap,
    _uv_run,
    _wrapped,
    api_files,
    call_name,
    candidates,
    commands,
    executed,
    expand,
    knowledge,
    literal_loops,
    markers,
    matches,
    messaging_script,
    option_files,
    patch_files,
    patched_text,
    redirections,
    shell_value,
    slow,
    split,
    time_budget,
    xargs_command,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path("tools/kb/config.toml")
PROJECTIONS = Path("tools/kb/projections.toml")
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
AGY_READS = ("read_file", "view_file", "view_file_outline", "view_code_item")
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
        if (
            isinstance(state, dict)
            and type(state.get("version")) is int
            and state["version"] == 1
            and state.get("project") == str(Path(root).resolve())
            and state.get("session_id") == key
            and state.get("mode") in ("on", "off")
        ):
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
    state = {
        "version": 1,
        "project": str(Path(root).resolve()),
        "session_id": session_key(session_id),
        "mode": mode,
    }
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
    return (
        tuple(tree.rstrip("/") for tree in config.get("trees", ())),
        tuple(config.get("git", ())),
        projections,
    )


class Guard(_GuardBashMixin, _GuardLangMixin):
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
        return next(
            (tree for tree in self.trees if relative == tree or relative.startswith(tree + "/")),
            None,
        )

    def projection(self, relative):
        """The active projection entry of a generated file."""
        if not relative:
            return None
        return next(
            (entry for entry in self.projections if matches(split(entry["path"])[0], relative)),
            None,
        )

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

    def path_check(self, path, mode):
        """The reason to deny one shell path, counted against PATH_BUDGET."""
        self.overdue()
        self.checked += 1
        if self.checked > PATH_BUDGET:
            raise Overrun(
                f"the call names more than {PATH_BUDGET} paths; use explicit file operands."
            )
        if mode == "search":
            return self.search("Grep", {"path": path})
        if mode in {"edit", "unknown"}:
            reason = self.edit({"file_path": path, "content": ""})
            if reason:
                return reason
        return self.read(path)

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
            return self.read(
                arguments.get("Path") or arguments.get("AbsolutePath") or arguments.get("File")
            )
        if tool == "edit_file":
            return self.edit(
                {
                    "file_path": arguments.get("Path"),
                    "old_string": arguments.get("Target", ""),
                    "new_string": arguments.get("Replacement", ""),
                    "replace_all": True,
                }
            )
        if tool == "write_file":
            return self.write_file(arguments)
        if tool == "write_to_file":
            path = arguments.get("TargetFile") or arguments.get("Path")
            content = arguments.get("CodeContent")
            if content is None:
                content = arguments.get("Content", "")
            return self.edit(
                {"file_path": path, "content": content if isinstance(content, str) else ""}
            )
        if tool == "replace_file_content":
            return self.edit(
                {
                    "file_path": arguments.get("TargetFile") or arguments.get("Path"),
                    "old_string": arguments.get("TargetContent", ""),
                    "new_string": arguments.get("ReplacementContent", ""),
                    "replace_all": bool(arguments.get("AllowMultiple")),
                }
            )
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
                    for item in chunks
                    if isinstance(item, dict)
                ]
                if edits:
                    return self.edit({"file_path": path, "edits": edits})
            return self.edit({"file_path": path, "content": ""})
        if tool == "grep_search":
            return self.search(
                "Grep", {"path": arguments.get("SearchPath") or arguments.get("Path")}
            )
        if tool == "find_by_name":
            return self.search(
                "Glob",
                {
                    "path": arguments.get("SearchDirectory") or arguments.get("Path"),
                    "pattern": arguments.get("Pattern", ""),
                },
            )
        if tool == "list_dir":
            return self.search(
                "Grep", {"path": arguments.get("DirectoryPath") or arguments.get("Path")}
            )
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
                    return (
                        f"cannot inspect apply_patch of {entry['path']}: {error}; "
                        f"regenerate it with `{entry['generator']}`."
                    )
                reason = self.edit({"file_path": path, "content": content})
                if reason:
                    return reason
        return None

    def edit(self, arguments):
        relative = self.relative(arguments.get("file_path") or arguments.get("notebook_path"))
        tree = self.tree(relative)
        if tree == "kb":
            return (
                f"{relative} belongs to the knowledge model and changes only through kb: "
                "`uv run kb sync` draws the generated names of kb/names.csv, and the "
                "write commands of tools/kb/SPEC.md section 12.3 change entity files."
            )
        if tree:
            return (
                f"{relative} is the L0 export of its layout: rerun "
                "`tools/ghidra/export-l0.sh` instead of editing it."
            )
        entry = self.projection(relative)
        if entry is None:
            return None
        file, section = split(entry["path"])
        if section and not self.touches_section(relative, section, arguments):
            return None
        inputs = entry.get("inputs", ())
        inputs = (
            ", ".join(inputs)
            if 0 < len(inputs) <= LISTED_INPUTS
            else f"the inputs that {PROJECTIONS.as_posix()} lists"
        )
        what = f"the {section} section of {file}" if section else relative
        return f"{what} is generated by `{entry['generator']}`; edit {inputs} and regenerate it."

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
            return first < 0 or last < first or new[first : last + len(end)] != text[start:stop]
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
            return (
                f"{relative} is L0: ask `uv run kb at {layout}:<address>`, "
                f'`uv run kb code {layout}:<address>`, or `uv run kb cypher "<query>"`.'
            )
        if self.guarded(relative):
            return (
                f"{relative} is a guarded projection: ask `uv run kb show <ref>`, "
                "`uv run kb where <ref>`, or `uv run kb find <words>`."
            )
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
                return (
                    f"{relative} lies in {guarded}, whose knowledge kb answers: search "
                    "with `uv run kb find <words>`."
                )
        return None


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
        json.dump(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": message,
                }
            },
            sys.stdout,
        )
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
        cwd = call.get("cwd") or (
            workspaces[0] if isinstance(workspaces, list) and workspaces else None
        )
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
        maintenance = (
            f"uv run kb guard off --session {session}"
            if session
            else "KB_GUARD=off in the hook environment"
        )
        return denial(
            f"{reason} ({maintenance} disables the guard for maintenance)", antigravity=antigravity
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # A call that the guard cannot decide is denied: status 2 blocks it
        # and returns the reason. `KB_GUARD=off` in the hook environment
        # disables a broken guard for maintenance.
        print(
            f"kb guard: cannot decide the call ({type(error).__name__}: {error}); "
            "KB_GUARD=off in the hook environment disables the guard for maintenance.",
            file=sys.stderr,
        )
        sys.exit(2)
