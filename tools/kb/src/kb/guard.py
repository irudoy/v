"""The `guard` check (tools/kb/SPEC.md, sections 13 and 15).

The tracked Claude Code, Codex, and Antigravity hook settings run
`tools/kb/hook.py` before every guarded tool, `.ignore` keeps ripgrep out of
the guarded trees and projections, and the hook denies what
`tools/kb/config.toml` and `tools/kb/projections.toml` guard: a read and an
edit in every tree, an edit of a file of every projection, and a read of every
guarded projection.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from kb import project, repo

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

SETTINGS = Path(".claude/settings.json")
CODEX_SETTINGS = Path(".codex/hooks.json")
AGY_SETTINGS = Path(".agents/hooks.json")
IGNORE = Path(".ignore")
HOOK = project.HOOK
TOOLS = ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Grep", "Glob", "Bash")
CODEX_TOOLS = (*TOOLS, "apply_patch")
AGY_TOOLS = (
    "read_file",
    "edit_file",
    "write_file",
    "run_command",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "grep_search",
    "find_by_name",
    "list_dir",
)


class _GuardInstance(Protocol):
    trees: Sequence[str]
    projections: Sequence[dict[str, object]]

    def decide(self, tool: str, arguments: dict[str, object]) -> object: ...


def _registered(root: Path, settings_path: Path = SETTINGS) -> set[str]:
    """The tools whose PreToolUse hooks run the guard."""
    settings = json.loads((root / settings_path).read_text(encoding="utf-8"))
    covered: set[str] = set()
    for group in settings.get("hooks", {}).get("PreToolUse", []):
        if any(
            item.get("type") == "command"
            and not item.get("async")
            and HOOK.as_posix() in item.get("command", "")
            for item in group.get("hooks", [])
        ):
            covered.update(group.get("matcher", "").split("|"))
    return covered


def _registered_agy(root: Path, settings_path: Path = AGY_SETTINGS) -> set[str]:
    """The tools whose enabled Antigravity PreToolUse hooks run the guard."""
    settings = json.loads((root / settings_path).read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise TypeError("hooks.json root must be a JSON object")
    covered: set[str] = set()
    for spec in settings.values():
        if not isinstance(spec, dict) or spec.get("enabled", True) is False:
            continue
        for group in spec.get("PreToolUse", []):
            if any(
                item.get("type", "command") == "command"
                and not item.get("async")
                and HOOK.as_posix() in item.get("command", "")
                for item in group.get("hooks", [])
            ):
                matcher = group.get("matcher", "")
                if matcher in ("*", ""):
                    covered.update(AGY_TOOLS)
                else:
                    covered.update(matcher.split("|"))
    return covered


def _check_settings(root: Path, files: Sequence[str]) -> list[str]:
    failures: list[str] = []
    configs: tuple[tuple[Path, tuple[str, ...], Callable[[Path, Path], set[str]]], ...] = (
        (SETTINGS, TOOLS, _registered),
        (CODEX_SETTINGS, CODEX_TOOLS, _registered),
        (AGY_SETTINGS, AGY_TOOLS, _registered_agy),
    )
    for settings, tools, reader in configs:
        if settings.as_posix() not in files:
            failures.append(
                f"{settings.as_posix()}: not tracked (fix: git add -f {settings.as_posix()})"
            )
        try:
            registered = reader(root, settings)
            missing = [tool for tool in tools if tool not in registered]
        except (OSError, ValueError, TypeError) as error:
            missing = list(tools)
            failures.append(f"{settings.as_posix()}: {error}")
        if missing:
            failures.append(
                f"{settings.as_posix()}: PreToolUse does not run {HOOK.as_posix()} "
                f"before {', '.join(missing)} (fix: add them to the matcher)"
            )
    return failures


def _check_ignore(
    root: Path,
    guard: _GuardInstance,
    guarded: list[dict[str, object]],
) -> list[str]:
    ignored = {
        line.strip()
        for line in (root / IGNORE).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    wanted = [f"/{tree}/" for tree in guard.trees]
    wanted.extend(
        f"/{option}"
        for entry in guarded
        for option in project.hook.expand(project.split(str(entry["path"]))[0])
    )
    return [
        f"{IGNORE.as_posix()}: {line} is not listed (fix: uv run kb project .ignore)"
        for line in wanted
        if line not in ignored
    ]


def _check_trees(root: Path, guard: _GuardInstance, files: Sequence[str]) -> list[str]:
    failures: list[str] = []
    for tree in guard.trees:
        sample = next((name for name in files if name.startswith(tree + "/")), f"{tree}/x")
        checks: tuple[tuple[str, dict[str, object]], ...] = (
            ("Read", {"file_path": str(root / sample)}),
            ("Edit", {"file_path": str(root / sample)}),
            (
                "apply_patch",
                {"command": f"*** Begin Patch\n*** Delete File: {sample}\n*** End Patch\n"},
            ),
            ("read_file", {"Path": str(root / sample)}),
            ("edit_file", {"Path": str(root / sample), "Target": "", "Replacement": ""}),
            ("write_file", {"Path": str(root / sample), "Content": ""}),
        )
        failures.extend(
            f"{HOOK.as_posix()}: {tool} of {sample} passes the guard of "
            f"{tree}/ (fix: [guard] trees of tools/kb/config.toml)"
            for tool, arguments in checks
            if guard.decide(tool, arguments) is None
        )
    return failures


def _check_projections(
    root: Path,
    guard: _GuardInstance,
    files: Sequence[str],
    guarded: list[dict[str, object]],
) -> list[str]:
    failures: list[str] = []
    fix = project.PATH.as_posix()
    for entry in guard.projections:
        entry_path = str(entry["path"])
        file, section = project.split(entry_path)
        sample = next((name for name in files if project.matches(file, name)), None)
        if sample is None:
            continue
        edit: dict[str, object] = {"file_path": str(root / sample)}
        agy_edit: dict[str, object] = {"Path": str(root / sample), "Target": "", "Replacement": ""}
        if section:
            text = (root / sample).read_text(encoding="utf-8")
            span = project.section_span(text, section)
            snippet = text[span[0] : span[1]] if span else ""
            edit.update(old_string=snippet, new_string="")
            agy_edit["Target"] = snippet
        patch = f"*** Begin Patch\n*** Delete File: {sample}\n*** End Patch\n"
        probes: list[tuple[str, str, dict[str, object]]] = [
            ("an edit", "Edit", edit),
            ("edit_file", "edit_file", agy_edit),
            ("write_file", "write_file", {"Path": str(root / sample), "Content": ""}),
            ("apply_patch", "apply_patch", {"command": patch}),
        ]
        if entry in guarded:
            probes.extend(
                (
                    ("a read of guarded", "Read", {"file_path": str(root / sample)}),
                    ("read_file of guarded", "read_file", {"Path": str(root / sample)}),
                )
            )
        for label, tool, arguments in probes:
            if guard.decide(tool, arguments) is None:
                qualifier = (
                    f"{label} {entry_path}" if "guarded" in label else f"{label} of {entry_path}"
                )
                failures.append(f"{HOOK.as_posix()}: {qualifier} passes the guard (fix: {fix})")
    return failures


def check(root: Path = repo.ROOT) -> list[str]:
    """Failure lines of the `guard` check."""
    files = project.tracked(root)
    guard = cast("_GuardInstance", project.hook.Guard(root))
    guarded = [entry for entry in guard.projections if entry.get("read") == "guarded"]
    return [
        *_check_settings(root, files),
        *_check_ignore(root, guard, guarded),
        *_check_trees(root, guard, files),
        *_check_projections(root, guard, files, guarded),
    ]
