"""Apply-patch grammar parsing and reconstruction helpers for `tools/kb/hook.py`."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, TypedDict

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
