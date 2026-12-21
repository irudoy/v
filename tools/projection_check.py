"""Compare a rendered projection with its complete on-disk file set."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


def compare(
    expected: Mapping[str, bytes],
    directory: Path | str,
    patterns: Iterable[str],
    *,
    regenerate: str,
) -> None:
    """Reject missing, extra, or changed files without changing the directory."""
    directory_path = Path(directory)
    found = {path.name for pattern in patterns for path in directory_path.glob(pattern)}
    failures = [
        f"{directory_path / name}: unexpected projection file"
        for name in sorted(found - expected.keys())
    ]
    for name, content in sorted(expected.items()):
        path = directory_path / name
        if not path.is_file():
            failures.append(f"{path}: missing")
        elif path.read_bytes() != content:
            failures.append(f"{path}: differs from its rendering")
    if failures:
        raise ValueError("\n".join(failures) + f"\nfix: {regenerate}")
