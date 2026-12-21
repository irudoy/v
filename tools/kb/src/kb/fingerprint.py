"""The fingerprint of the compiler inputs (tools/kb/SPEC.md, section 9.4).

The fingerprint is the SHA-256 of the sorted (path, git blob hash) pairs of
every file input, followed by the compiler and schema versions. It covers the
working tree: a modified input contributes the blob hash of its current
content. `.kb/cache/hashes.json` keeps each input hash with its size,
modification time, and file status change time.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

import kb
from kb import compatibility, publication, repo
from kb import compile as kb_compile

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

CACHE = repo.STATE / "cache" / "hashes.json"
ABSENT = "absent"


def blob(data: bytes) -> str:
    """The git blob hash of file content."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def inputs(root: Path = repo.ROOT) -> list[str]:
    """Every input path of the compiler: the model inputs, the L0 of every
    layout, and the images of the catalog."""
    found = set(kb_compile.inputs(root))
    found.update(compatibility.FRAMEWORK)
    for layout_id, layout in repo.layouts(root).items():
        if not repo.has_l0(layout):
            continue
        base = root / repo.L0 / layout_id
        found.update(path.relative_to(root).as_posix() for path in base.iterdir() if path.is_file())
    for image in repo.images(root).values():
        found.add(image.path.relative_to(root).as_posix())
    return sorted(found)


class Hashes:
    """Blob hashes of working-tree files, cached by size and timestamps."""

    def __init__(self, root: Path = repo.ROOT) -> None:
        self.root = root
        self.path = root / CACHE
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            self.entries: dict[str, list[object]] = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            self.entries = {}
        self.changed = False

    def of(self, path: str) -> str:
        full = self.root / path
        try:
            stat = full.stat()
        except FileNotFoundError:
            return ABSENT
        entry = self.entries.get(path)
        if (
            entry is not None
            and len(entry) == 4
            and entry[0] == stat.st_size
            and entry[1] == stat.st_mtime_ns
            and entry[3] == stat.st_ctime_ns
            and isinstance(entry[2], str)
        ):
            return entry[2]
        digest_value = blob(full.read_bytes())
        self.entries[path] = [stat.st_size, stat.st_mtime_ns, digest_value, stat.st_ctime_ns]
        self.changed = True
        return digest_value

    def save(self) -> None:
        if not self.changed:
            return
        with repo.cache_output(self.path) as output:
            output.write(json.dumps(self.entries, sort_keys=True))
        self.changed = False


def digest(pairs: Iterable[tuple[str, str]]) -> str:
    """SHA-256 of (path, blob) pairs followed by the compiler and schema versions."""
    text = "".join(f"{path}\t{value}\n" for path, value in sorted(pairs))
    text += f"compiler\t{kb.__version__}\nschema\t{kb_compile.SCHEMA}\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Fingerprint:
    value: str
    blobs: dict[str, str]

    def part(self, predicate: Callable[[str], object]) -> str:
        """The digest of the inputs whose path satisfies the predicate."""
        return digest((path, value) for path, value in self.blobs.items() if predicate(path))


def catalog_blob(root: Path = repo.ROOT) -> str:
    """Git blob hash of the active-only slice of rom-images/roms.csv."""
    path = root / repo.CATALOG
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return ABSENT
    return blob(repo.active_catalog_bytes(data))


def compute(root: Path = repo.ROOT) -> Fingerprint:
    publication.require_clean(root)
    hashes = Hashes(root)
    catalog_path = repo.CATALOG.as_posix()
    blobs = {
        path: (catalog_blob(root) if path == catalog_path else hashes.of(path))
        for path in inputs(root)
    }
    hashes.save()
    return Fingerprint(digest(blobs.items()), blobs)


def _git(root: Path, *args: str) -> bytes:
    git_bin = shutil.which("git")
    if git_bin is None:
        raise repo.KbError("git executable not found")
    result = subprocess.run([git_bin, *args], cwd=root, capture_output=True, check=False)  # noqa: S603
    if result.returncode != 0:
        raise repo.KbError(f"git {' '.join(args)}: {result.stderr.decode().strip()}")
    return result.stdout


def head(root: Path = repo.ROOT) -> tuple[str, dict[str, str]]:
    """The commit of HEAD and {path: blob hash} of its tree."""
    commit = _git(root, "rev-parse", "HEAD").decode().strip()
    blobs: dict[str, str] = {}
    for entry in _git(root, "ls-tree", "-r", "-z", "--full-tree", "HEAD").split(b"\0"):
        if not entry:
            continue
        meta, _, path = entry.partition(b"\t")
        _, kind, value = meta.decode().split()
        if kind == "blob":
            blobs[path.decode()] = value
    catalog_path = repo.CATALOG.as_posix()
    if catalog_path in blobs:
        raw = _git(root, "cat-file", "blob", blobs[catalog_path])
        blobs[catalog_path] = blob(repo.active_catalog_bytes(raw))
    return commit, blobs


def dirty(fingerprint: Fingerprint, blobs: Mapping[str, str]) -> list[str]:
    """Input paths whose working-tree content differs from HEAD."""
    return sorted(
        path for path, value in fingerprint.blobs.items() if blobs.get(path, ABSENT) != value
    )
