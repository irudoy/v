"""Passive references to repository evidence retained under a Git tag.

The form is ``git:<tag>:<repository-path>[#fragment]``. Parsing verifies
syntax only; it neither resolves a tag nor reads or executes archived files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

STOCK_ARCHIVE = "archive/stock-proofs-2026-10-26"


@dataclass(frozen=True)
class ArchiveRef:
    tag: str
    path: str
    fragment: str | None = None

    def __str__(self) -> str:
        suffix = "" if self.fragment is None else f"#{self.fragment}"
        return f"git:{self.tag}:{self.path}{suffix}"


def _valid_tag(tag: str) -> bool:
    return (
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", tag) is not None
        and ".." not in tag
        and all(
            part and not part.startswith(".") and not part.endswith((".", ".lock"))
            for part in tag.split("/")
        )
    )


def _valid_path(path: str) -> bool:
    parsed = PurePosixPath(path)
    return (
        bool(path)
        and path != "."
        and not parsed.is_absolute()
        and ".." not in parsed.parts
        and str(parsed) == path
        and "\\" not in path
        and ":" not in path
        and all(32 <= ord(char) != 127 for char in path)
    )


def parse(value: object) -> ArchiveRef | None:
    """Return an archive reference, or None for an ordinary reference.

    A malformed ``git:`` reference raises ValueError rather than falling
    through to a current filesystem path.
    """
    if not isinstance(value, str) or not value.startswith("git:"):
        return None
    parts = value.split(":", 2)
    if len(parts) != 3:
        raise ValueError("archive evidence requires git:<tag>:<repository-path>")
    _, tag, body = parts
    if not _valid_tag(tag):
        raise ValueError("archive evidence has an invalid Git tag name")
    path, separator, fragment = body.partition("#")
    if not _valid_path(path):
        raise ValueError("archive evidence requires a canonical repository-relative path")
    if separator and (
        not fragment
        or "#" in fragment
        or any(char.isspace() or ord(char) < 32 for char in fragment)
    ):
        raise ValueError("archive evidence has an invalid fragment")
    return ArchiveRef(tag, path, fragment if separator else None)


def _exact(before: object, after: object) -> bool:
    if type(before) is not type(after):
        return False
    if isinstance(before, dict) and isinstance(after, dict):
        return before.keys() == after.keys() and all(
            _exact(value, after[key]) for key, value in before.items()
        )
    if isinstance(before, (list, tuple)) and isinstance(after, (list, tuple)):
        return len(before) == len(after) and all(
            _exact(old, new) for old, new in zip(before, after, strict=True)
        )
    return before == after


def _normalize_entry(previous: object, current: object) -> dict[object, object] | None:
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return None
    entry: dict[object, object] = dict(current)
    for key in ("path", "key"):
        if previous.get(key) != entry.get(key):
            ref = previous.get(key)
            if (
                not isinstance(ref, str)
                or ref.startswith("git:")
                or entry.get(key) != f"git:{STOCK_ARCHIVE}:{ref}"
            ):
                return None
            try:
                parse(entry[key])
            except ValueError:
                return None
            entry[key] = ref
    return entry


def archive_equivalent(before: object, after: object) -> bool:
    """Whether only evidence refs acquire the stock archive prefix.

    Every other value, evidence position and locator fragment stays exact.
    This comparison neither resolves references nor reads archived sources.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    old, new = before.get("evidence"), after.get("evidence")
    if not isinstance(old, list) or not isinstance(new, list) or len(old) != len(new):
        return False
    normalized: list[dict[object, object]] = []
    for previous, current in zip(old, new, strict=True):
        entry = _normalize_entry(previous, current)
        if entry is None:
            return False
        normalized.append(entry)
    return _exact(before, {**after, "evidence": normalized})
