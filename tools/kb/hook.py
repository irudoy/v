"""The access guard of the knowledge model (tools/kb/SPEC.md, section 15).

Claude Code, Codex, and Antigravity run this hook before registered file,
search, and patch tools. Codex reports file patches as `apply_patch`.
Antigravity sends camelCase `toolCall` payloads with `conversationId` and reads
denial decisions from top-level `decision`/`reason` JSON (empty stdout passes
through to the normal permission flow). It reads the tool call as JSON on
standard input and denies a call that reads or searches a guarded tree or
projection, or edits a guarded tree or any projection, with a reason that names
the command to use.

It uses only the Python standard library and reads its lists from
`tools/kb/config.toml` (`[guard]`) and `tools/kb/projections.toml`. `kb guard`
records a session override; without an override, `KB_GUARD=off` in the hook
environment disables it. An unsupported Python interpreter produces a
deliberate denial, and any other failure denies the call with exit status 2.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    from collections.abc import Sequence


class PatchChange(TypedDict, total=False):
    kind: str
    path: str
    body: list[str]
    move: str


def _append_patch_line(current: PatchChange | None, line: str) -> None:
    if current is None or current["kind"] == "Delete":
        raise ValueError("unexpected patch body")
    if current["kind"] == "Add" and not line.startswith("+"):
        raise ValueError("unexpected added-file line")
    if current["kind"] == "Update" and not (
        not line
        or line[0] in " +-"
        or line == "@@"
        or line.startswith("@@ ")
        or line == "*** End of File"
    ):
        raise ValueError("unexpected update line")
    current["body"].append(line)


def patch_files(command: object) -> list[PatchChange]:
    """File operations of the apply_patch grammar, including rename targets."""
    if not isinstance(command, str):
        raise TypeError("patch command is not a string")
    lines = command.strip().splitlines()
    if len(lines) < 2 or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        raise ValueError("missing patch delimiters")
    changes: list[PatchChange] = []
    current: PatchChange | None = None
    for line in lines[1:-1]:
        match = re.fullmatch(r"\*\*\* (Add|Update|Delete) File: (.+)", line)
        if match:
            current = {"kind": match[1], "path": match[2], "body": []}
            changes.append(current)
        elif line.startswith("*** Move to: "):
            if current is None or current["kind"] != "Update" or "move" in current:
                raise ValueError("unexpected move target")
            current["move"] = line[len("*** Move to: ") :]
            if not current["move"]:
                raise ValueError("empty move target")
        else:
            _append_patch_line(current, line)
    return changes


def _patch_index(lines: list[str], expected: list[str], start: int, *, eof: bool = False) -> int:
    """Locate patch context, with the whitespace matching of apply_patch."""
    if not expected:
        return len(lines) if eof else start
    positions: Sequence[int] = (
        [len(lines) - len(expected)] if eof else range(start, len(lines) - len(expected) + 1)
    )
    for normalize in (lambda line: line, str.rstrip, str.strip):
        wanted = [normalize(line) for line in expected]
        for index in positions:
            if (
                index >= start
                and [normalize(line) for line in lines[index : index + len(expected)]] == wanted
            ):
                return index
    if eof:
        return _patch_index(lines, expected, start)
    raise ValueError("patch context does not match")


def patched_text(text: str, body: Sequence[str]) -> str:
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
        position = _patch_index(lines, before, cursor, eof=eof)
        chunks.append((position, len(before), after))
        cursor = position + len(before)
    for position, count, after in reversed(chunks):
        lines[position : position + count] = after
    return "\n".join(lines) + "\n"


ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path("tools/kb/config.toml")
PROJECTIONS = Path("tools/kb/projections.toml")
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
AGY_READS = ("read_file", "view_file", "view_file_outline", "view_code_item")
AGY_EDITS = frozenset(
    {
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
    }
)
# An edit reason lists the inputs of a projection up to this many.
LISTED_INPUTS = 4
BRACES = re.compile(r"\{([^{}]*)\}")
EXPANSIONS = 256


def _expanduser_str(path: str) -> str:
    if not path.startswith("~"):
        return path
    expanded = str(Path(path).expanduser())
    if path.endswith("/") and not expanded.endswith("/"):
        return expanded + "/"
    return expanded


def split(path: str) -> tuple[str, str | None]:
    """(file, section) of a projection path `<file>#<section>`."""
    file, _, section = path.partition("#")
    return file, section or None


def expand(pattern: str, limit: int = EXPANSIONS) -> list[str]:
    """The patterns of a path whose `{a,b}` lists alternatives, in order."""
    found: list[str] = []
    pending = [pattern]
    while pending:
        item = pending.pop()
        match = BRACES.search(item)
        if match is None:
            found.append(item)
        else:
            pending.extend(
                reversed(
                    [
                        item[: match.start()] + choice + item[match.end() :]
                        for choice in match.group(1).split(",")
                    ]
                )
            )
        if len(found) + len(pending) > limit:
            raise ValueError(f"more than {limit} alternatives")
    return found


def matches(pattern: str, relative: str) -> bool:
    """Whether a repository path matches a projection path pattern segment by segment."""
    names = relative.split("/")
    for option in expand(pattern):
        parts = option.split("/")
        if len(parts) == len(names) and all(
            fnmatch.fnmatchcase(name, part) for part, name in zip(parts, names, strict=True)
        ):
            return True
    return False


def markers(name: str) -> tuple[str, str]:
    return f"<!-- {name}:begin -->", f"<!-- {name}:end -->"


def knowledge(relative: str) -> str:
    """The commands that answer a file under kb/."""
    parts = relative.split("/")
    if relative == "kb/names.csv":
        return (
            "ask `uv run kb show <layout>:<address>` or `uv run kb show <name>` for a "
            "generated name, and `uv run kb log <ref>` for its former names."
        )
    if len(parts) == 3 and parts[2].endswith(".toml"):
        ref = f"{parts[2][: -len('.toml')]}/{parts[1]}"
        return f"ask `uv run kb show {ref}` or `uv run kb raw {ref}`."
    return "ask `uv run kb show <ref>`, `uv run kb raw <ref>`, or `uv run kb find <words>`."


def session_key(session_id: object) -> str | None:
    """Canonical UUID of an explicit root session, or None."""
    try:
        return str(uuid.UUID(session_id)) if isinstance(session_id, str) else None
    except ValueError:
        return None


def session_state_path(root: Path | str, session_id: object) -> Path:
    """Local state keyed by the canonical project path and root session UUID."""
    key = session_key(session_id)
    if key is None:
        raise ValueError("an explicit session UUID is required")
    project = str(Path(root).resolve())
    digest = hashlib.sha256(project.encode("utf-8")).hexdigest()
    return Path.home() / ".local/state/vq-kb-guard" / digest / f"{key}.json"


def session_mode(root: Path | str, session_id: object) -> str | None:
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
        ):
            mode = state.get("mode")
            if isinstance(mode, str) and mode in ("on", "off"):
                return mode
    except (OSError, ValueError):
        pass
    return None


def set_session_mode(root: Path | str, session_id: object, mode: str) -> Path:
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
        os.replace(name, path)  # noqa: PTH105
    finally:
        temp_path = Path(name)
        if temp_path.exists():
            temp_path.unlink()
    return path


def load(root: Path = ROOT) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    """(trees, active projections) of the repository at `root`."""
    import tomllib  # noqa: PLC0415

    def read(path: Path) -> dict[str, Any]:
        return tomllib.loads((root / path).read_text(encoding="utf-8"))

    config = read(CONFIG).get("guard", {})
    projections = read(PROJECTIONS).get("projection", [])
    return tuple(tree.rstrip("/") for tree in config.get("trees", ())), projections


class Guard:
    def __init__(self, root: Path | str = ROOT, cwd: Path | str | None = None) -> None:
        self.root = Path(root).resolve()
        self.cwd = Path(cwd) if cwd is not None and str(cwd) else self.root
        self.trees, self.projections = load(self.root)

    # Paths ---------------------------------------------------------------

    def relative(self, text: str | None, cwd: Path | None = None) -> str | None:
        """The repository path of a file path, or None outside the repository;
        a symbolic link counts as its target."""
        if text is None or not text:
            return None
        path = Path(_expanduser_str(text))
        if not path.is_absolute():
            path = (cwd or self.cwd) / path
        for candidate in (path.resolve(), Path(os.path.normpath(path))):
            try:
                relative = candidate.relative_to(self.root).as_posix()
            except ValueError:
                continue
            return "" if relative == "." else relative
        return None

    def tree(self, relative: str | None) -> str | None:
        """The guarded tree that holds a repository path."""
        if relative is None or not relative:
            return None
        return next(
            (tree for tree in self.trees if relative == tree or relative.startswith(tree + "/")),
            None,
        )

    def projection(self, relative: str | None) -> dict[str, Any] | None:
        """The active projection entry of a generated file."""
        if relative is None or not relative:
            return None
        return next(
            (entry for entry in self.projections if matches(split(entry["path"])[0], relative)),
            None,
        )

    def guarded(self, relative: str | None) -> str | None:
        """A guarded tree, or the path of a guarded projection, that holds a
        repository path; None for any other path. A directory above them is
        open: `.ignore` keeps its searches out of them."""
        tree = self.tree(relative)
        if tree is not None:
            return tree + "/"
        entry = self.projection(relative)
        if entry is not None and entry.get("read") == "guarded" and "#" not in entry["path"]:
            return str(entry["path"])
        return None

    # Decisions -----------------------------------------------------------

    def decide(self, tool: str, arguments: dict[str, Any]) -> str | None:
        """The reason to deny a file, search, or patch tool call, or None to pass."""
        if tool in EDITS:
            return self.edit(arguments)
        if tool == "Read":
            return self.read(arguments.get("file_path"))
        if tool in ("Grep", "Glob"):
            return self.search(tool, arguments)
        if tool == "apply_patch":
            return self.patch(arguments.get("command", ""))
        return self._decide_antigravity(tool, arguments)

    def _decide_antigravity_edit(self, tool: str, arguments: dict[str, Any]) -> str | None:
        if tool == "write_file":
            return self.write_file(arguments)
        payload: dict[str, Any]
        if tool == "edit_file":
            path = arguments.get("Path")
            edits_arg = arguments.get("Edits")
            edits = (
                [
                    {
                        "old_string": item.get("Target", ""),
                        "new_string": item.get("Replacement", ""),
                        "replace_all": True,
                    }
                    for item in edits_arg
                    if isinstance(item, dict)
                ]
                if isinstance(edits_arg, list)
                else []
            )
            payload = (
                {"file_path": path, "edits": edits}
                if edits
                else {
                    "file_path": path,
                    "old_string": arguments.get("Target", ""),
                    "new_string": arguments.get("Replacement", ""),
                    "replace_all": True,
                }
            )
        elif tool == "write_to_file":
            path = arguments.get("TargetFile") or arguments.get("Path")
            content = arguments.get("CodeContent")
            if content is None:
                content = arguments.get("Content", "")
            payload = {"file_path": path, "content": content if isinstance(content, str) else ""}
        elif tool == "replace_file_content":
            payload = {
                "file_path": arguments.get("TargetFile") or arguments.get("Path"),
                "old_string": arguments.get("TargetContent", ""),
                "new_string": arguments.get("ReplacementContent", ""),
                "replace_all": bool(arguments.get("AllowMultiple")),
            }
        else:
            path = arguments.get("TargetFile") or arguments.get("Path")
            chunks = arguments.get("ReplacementChunks")
            edits = (
                [
                    {
                        "old_string": item.get("TargetContent", ""),
                        "new_string": item.get("ReplacementContent", ""),
                        "replace_all": bool(item.get("AllowMultiple")),
                    }
                    for item in chunks
                    if isinstance(item, dict)
                ]
                if isinstance(chunks, list)
                else []
            )
            payload = (
                {"file_path": path, "edits": edits} if edits else {"file_path": path, "content": ""}
            )
        return self.edit(payload)

    def _decide_antigravity_search(self, tool: str, arguments: dict[str, Any]) -> str | None:
        if tool == "find_by_name":
            return self.search(
                "Glob",
                {
                    "path": arguments.get("SearchDirectory") or arguments.get("Path"),
                    "pattern": arguments.get("Pattern", ""),
                },
            )
        path_key = "SearchPath" if tool == "grep_search" else "DirectoryPath"
        return self.search("Grep", {"path": arguments.get(path_key) or arguments.get("Path")})

    def _decide_antigravity(self, tool: str, arguments: dict[str, Any]) -> str | None:
        if tool in AGY_READS:
            return self.read(
                arguments.get("Path") or arguments.get("AbsolutePath") or arguments.get("File")
            )
        if tool in AGY_EDITS:
            return self._decide_antigravity_edit(tool, arguments)
        if tool in {"grep_search", "find_by_name", "list_dir"}:
            return self._decide_antigravity_search(tool, arguments)
        return None

    def write_file(self, arguments: dict[str, Any]) -> str | None:
        """Inspect Antigravity write_file, preserving marked sections on Append."""
        path = arguments.get("Path")
        raw = arguments.get("Content", "")
        content = raw if isinstance(raw, str) else ""
        if arguments.get("Append"):
            relative = self.relative(path)
            if relative is not None and relative:
                try:
                    existing = (self.root / relative).read_text(encoding="utf-8")
                except OSError:
                    existing = ""
                content = existing + content
        return self.edit({"file_path": path, "content": content})

    def patch(self, command: object) -> str | None:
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
            if reason is not None:
                return reason
            if move is not None and move:
                reason = self.edit({"file_path": move, "content": ""})
                if reason is not None:
                    return reason
            relative = self.relative(path)
            entry = self.projection(relative)
            if (
                change["kind"] == "Update"
                and entry is not None
                and "#" in entry["path"]
                and relative is not None
                and relative
            ):
                try:
                    original = (self.root / relative).read_text(encoding="utf-8")
                    content = patched_text(original, change["body"])
                except (OSError, ValueError) as error:
                    return (
                        f"cannot inspect apply_patch of {entry['path']}: {error}; "
                        f"regenerate it with `{entry['generator']}`."
                    )
                reason = self.edit({"file_path": path, "content": content})
                if reason is not None:
                    return reason
        return None

    def edit(self, arguments: dict[str, Any]) -> str | None:
        relative = self.relative(arguments.get("file_path") or arguments.get("notebook_path"))
        tree = self.tree(relative)
        if tree == "kb":
            return (
                f"{relative} belongs to the knowledge model and changes only through kb: "
                "`uv run kb sync` draws the generated names of kb/names.csv, and the "
                "write commands of tools/kb/SPEC.md section 12.3 change entity files."
            )
        if tree is not None:
            return (
                f"{relative} is the L0 export of its layout: rerun "
                "`tools/ghidra/export-l0.sh` instead of editing it."
            )
        entry = self.projection(relative)
        if entry is None or relative is None:
            return None
        file, section = split(entry["path"])
        if section is not None and not self.touches_section(relative, section, arguments):
            return None
        inputs = entry.get("inputs", ())
        inputs_text = (
            ", ".join(inputs)
            if 0 < len(inputs) <= LISTED_INPUTS
            else f"the inputs that {PROJECTIONS.as_posix()} lists"
        )
        what = f"the {section} section of {file}" if section is not None else relative
        return (
            f"{what} is generated by `{entry['generator']}`; edit {inputs_text} and regenerate it."
        )

    def touches_section(self, relative: str, name: str, arguments: dict[str, Any]) -> bool:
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
            new = str(arguments["content"])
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

    def read(self, file_path: str | None) -> str | None:
        relative = self.relative(file_path)
        tree = self.tree(relative)
        if tree == "kb":
            return f"{relative} is a knowledge file: {knowledge(relative or '')}"
        if tree is not None and relative is not None:
            parts = relative.split("/")
            layout = parts[1] if len(parts) > 2 else "<layout>"
            return (
                f"{relative} is L0: ask `uv run kb at {layout}:<address>`, "
                f'`uv run kb code {layout}:<address>`, or `uv run kb cypher "<query>"`.'
            )
        if self.guarded(relative) is not None:
            return (
                f"{relative} is a guarded projection: ask `uv run kb show <ref>`, "
                "`uv run kb where <ref>`, or `uv run kb find <words>`."
            )
        return None

    def search(self, tool: str, arguments: dict[str, Any]) -> str | None:
        base = arguments.get("path") or str(self.cwd)
        places = [base]
        if tool == "Glob":
            prefix: list[str] = []
            for part in arguments.get("pattern", "").split("/"):
                if any(char in part for char in "*?[{"):
                    break
                prefix.append(part)
            if prefix:
                places.append(str(Path(base, *prefix)))
        for place in places:
            relative = self.relative(place)
            guarded = self.guarded(relative)
            if guarded is not None:
                return (
                    f"{relative} lies in {guarded}, whose knowledge kb answers: search "
                    "with `uv run kb find <words>`."
                )
        return None


def is_antigravity(call: object) -> bool:
    """Whether stdin uses the Antigravity camelCase PreToolUse envelope."""
    return isinstance(call, dict) and (
        isinstance(call.get("toolCall"), dict) or "conversationId" in call
    )


def denial(reason: str, *, antigravity: bool = False) -> int:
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


def main() -> int:
    if sys.version_info < (3, 11):  # noqa: UP036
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
                "Python 3.11 with tomllib is required; "
                "restore the working tree's .venv interpreter.",
                antigravity=antigravity,
            )
        raise
    if reason is not None:
        session = session_key(raw_session)
        maintenance = (
            f"uv run kb guard off --session {session}"
            if session is not None
            else "KB_GUARD=off in the hook environment"
        )
        return denial(
            f"{reason} ({maintenance} disables the guard for maintenance)", antigravity=antigravity
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:  # noqa: BLE001
        # A call that the guard cannot decide is denied: status 2 blocks it
        # and returns the reason. `KB_GUARD=off` in the hook environment
        # disables a broken guard for maintenance.
        print(
            f"kb guard: cannot decide the call ({type(error).__name__}: {error}); "
            "KB_GUARD=off in the hook environment disables the guard for maintenance.",
            file=sys.stderr,
        )
        sys.exit(2)
