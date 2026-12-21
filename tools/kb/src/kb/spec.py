"""Machine-owned KB command, ownership and benchmark contracts."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import repo
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping

PATH = Path("tools/kb/contracts.toml")
BENCH = Path("tools/kb/bench.toml")
OWNERSHIP = "Ownership"


def table(heading: str, root: Path = repo.ROOT) -> list[list[str]]:
    """Read declarative contract rows without reading documentation."""
    document = tomllib.loads((root / PATH).read_text(encoding="utf-8"))
    try:
        rows = document["table"][heading]["rows"]
    except KeyError as error:
        raise KbError(f"{PATH}: missing contract {heading!r}", code=2) from error
    if not isinstance(rows, list) or not all(
        isinstance(row, list) and all(isinstance(cell, str) for cell in row) for row in rows
    ):
        raise KbError(f"{PATH}: {heading!r} requires string-cell rows", code=2)
    return [[str(cell) for cell in row] for row in rows]


def plain(cell: str) -> str:
    return cell.replace("`", "")


# The capabilities beyond the synchronized graph that a benchmark question may
# require. `kb bench --check` answers only the questions that require none.
NEEDS = {
    "ghidra": "the pinned Ghidra installation and the project or verified "
    "decompilation cache of the image"
}


def questions(root: Path = repo.ROOT) -> list[dict[str, Any]]:
    """The benchmark owner supplies question identities and budgets."""
    keys = ("id", "question", "command", "budget")
    return [
        {key: item[key] for key in keys}
        for item in tomllib.loads((root / BENCH).read_text(encoding="utf-8"))["question"]
    ]


def expectations(question: Mapping[str, Any]) -> list[re.Pattern[str]]:
    """Compile the required content of a benchmark question as multiline regexes.
    A missing or empty contract cannot accept an answer."""
    label = f"question {question.get('id', '?')}: expect"
    stated = question.get("expect")
    if not isinstance(stated, list) or not stated:
        raise KbError(f"{label} requires a nonempty array of regular expressions", code=2)
    found: list[re.Pattern[str]] = []
    for text in stated:
        if not isinstance(text, str) or not text.strip():
            raise KbError(f"{label} contains an empty or non-string pattern", code=2)
        try:
            pattern = re.compile(text, re.MULTILINE)
        except re.error as error:
            raise KbError(f"{label} has invalid pattern {text!r}: {error}", code=2) from error
        if pattern.search("") is not None:
            raise KbError(f"{label} pattern {text!r} accepts empty content", code=2)
        found.append(pattern)
    return found


def needs(question: Mapping[str, Any]) -> tuple[str, ...]:
    """The capabilities of `NEEDS` that a benchmark question requires besides
    the synchronized graph; none when the question states no `needs`."""
    stated = question.get("needs", [])
    if (
        not isinstance(stated, list)
        or not all(isinstance(item, str) and item in NEEDS for item in stated)
        or len(set(stated)) != len(stated)
    ):
        raise KbError(
            f"question {question.get('id', '?')}: needs lists distinct "
            f"capabilities of {sorted(NEEDS)}",
            code=2,
        )
    return tuple(str(item) for item in stated)
