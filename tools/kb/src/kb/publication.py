"""Durable source publication and exact-file recovery for native KB writes.

The journal precedes every source mutation and stays until the enclosing
publication, including its graph synchronization, completes. Recovery restores
previous bytes only when every current file is one of the recorded states.
It does not accept a batch, relax a source gate, or roll back the derived graph.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import stat
import tempfile
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import repo, vocab

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

PATH = repo.STATE / "publication.json"
_active: ContextVar[dict[Path, Publication] | None] = ContextVar(
    "kb_source_publications", default=None
)


def _active_publications() -> dict[Path, Publication]:
    current = _active.get()
    return current if current is not None else {}


def pending(root: Path = repo.ROOT) -> bool:
    path = root / PATH
    return path.exists() or path.is_symlink()


def require_clean(root: Path = repo.ROOT) -> None:
    if root.resolve() not in _active_publications() and pending(root):
        raise repo.KbError(
            f"an incomplete KB publication is recorded in {PATH}; "
            "run `uv run kb recover --status`, then `uv run kb recover`",
            code=6,
        )


def _target(root: Path, path: Path | str) -> Path:
    rel = Path(path)
    owned = (
        len(rel.parts) == 3
        and rel.parts[0] == "kb"
        and rel.parts[1] in vocab.KINDS
        and rel.suffix == ".toml"
    )
    allowed = {
        Path("kb/names.csv"),
        repo.OWNER_CONFIG,
        repo.CONFIG,
        repo.HOMOLOGY,
        Path("rom-images/homology.csv"),
    }
    interpolation = (
        re.fullmatch(r"defs/registries/[A-Z0-9]+\.interp\.csv", rel.as_posix()) is not None
    )
    if rel.is_absolute() or ".." in rel.parts or not (owned or interpolation or rel in allowed):
        raise repo.KbError(f"{rel}: not a supported KB publication source", code=3)
    target = root / rel
    _no_links(root, target)
    return target


def _no_links(root: Path, target: Path) -> None:
    current = root
    for part in target.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise repo.KbError(
                f"{current.relative_to(root)}: a publication path is a symlink", code=3
            )


def _snapshot(target: Path) -> dict[str, Any] | None:
    try:
        metadata = target.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(metadata.st_mode):
        raise repo.KbError(f"{target}: a publication source is not a regular file", code=3)
    return {
        "data": base64.b64encode(target.read_bytes()).decode("ascii"),
        "mode": stat.S_IMODE(metadata.st_mode),
    }


def _state(snapshot: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    data = base64.b64decode(snapshot["data"], validate=True)
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "mode": snapshot["mode"],
    }


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _replace(target: Path, data: bytes, mode: int) -> None:
    """One durable replacement; an interrupted publication retains its journal."""
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            os.fchmod(output.fileno(), mode)
            output.flush()
            os.fsync(output.fileno())
        temp_path.replace(target)
        _sync_directory(target.parent)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _remove(target: Path) -> None:
    if target.exists():
        target.unlink()
        _sync_directory(target.parent)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate journal key {key!r}")
        result[key] = value
    return result


class Publication:
    def __init__(self, root: Path, document: dict[str, Any] | None = None) -> None:
        from kb import lock  # noqa: PLC0415

        self.root = root.resolve()
        self.document: dict[str, Any] = (
            document
            if document is not None
            else {
                "version": 2,
                "root": str(self.root),
                "id": uuid.uuid4().hex,
                "entries": {},
                "lock_timeout": lock.publication_timeout(self.root),
            }
        )

    def save(self) -> None:
        target = self.root / PATH
        _no_links(self.root, target)
        _replace(target, (json.dumps(self.document, sort_keys=True) + "\n").encode(), 0o600)

    def register(self, changes: Mapping[Any, str | None]) -> None:
        entries = self.document["entries"]
        for path, text in sorted(changes.items(), key=lambda item: str(item[0])):
            target = _target(self.root, path)
            key = target.relative_to(self.root).as_posix()
            current = _snapshot(target)
            if key not in entries:
                entries[key] = {"before": current, "states": [_state(current)]}
            elif _state(current) not in entries[key]["states"]:
                raise repo.KbError(
                    f"{key}: changes outside the active publication; "
                    "the recovery journal is retained",
                    code=3,
                )
            mode = current["mode"] if current is not None else 0o644
            after = (
                None
                if text is None
                else {"data": base64.b64encode(text.encode("utf-8")).decode(), "mode": mode}
            )
            state = _state(after)
            if state not in entries[key]["states"]:
                entries[key]["states"].append(state)
        self.save()

    def write(self, changes: Mapping[Any, str | None]) -> None:
        for path, text in sorted(changes.items(), key=lambda item: str(item[0])):
            target = _target(self.root, path)
            entry = self.document["entries"][target.relative_to(self.root).as_posix()]
            current = _snapshot(target)
            if _state(current) not in entry["states"]:
                raise repo.KbError(
                    f"{path}: changes outside the active publication; "
                    "the recovery journal is retained",
                    code=3,
                )
            if text is None:
                _remove(target)
            else:
                _replace(
                    target, text.encode("utf-8"), current["mode"] if current is not None else 0o644
                )

    def conflicts(self) -> list[str]:
        conflicts: list[str] = []
        for path, entry in sorted(self.document["entries"].items()):
            try:
                current = _state(_snapshot(_target(self.root, path)))
                if current not in entry["states"]:
                    conflicts.append(
                        f"{path}: current content or mode is outside the publication; "
                        "preserve the edit separately, return this path to a recorded "
                        "state and retry `uv run kb recover`; reapply the edit through "
                        "a KB batch after recovery; do not delete the journal"
                    )
            except (OSError, repo.KbError) as error:
                conflicts.append(f"{path}: {error}")
        return conflicts

    def restore(self) -> None:
        conflicts = self.conflicts()
        if conflicts:
            raise repo.KbError(
                "recovery refuses external changes; nothing is restored:\n" + "\n".join(conflicts),
                code=3,
            )
        for path, entry in sorted(self.document["entries"].items()):
            target = _target(self.root, path)
            current = _snapshot(target)
            if _state(current) not in entry["states"]:
                raise repo.KbError(f"{path}: changes during recovery; journal retained", code=3)
            before = entry["before"]
            if current == before:
                continue
            if before is None:
                _remove(target)
            else:
                _replace(target, base64.b64decode(before["data"], validate=True), before["mode"])
        self.finish()

    def finish(self) -> None:
        _remove(self.root / PATH)


def _validate_document(root: Path, raw: object) -> dict[str, Any]:
    document: Any = raw
    if (
        isinstance(document, dict)
        and type(document.get("version")) is int
        and document["version"] == 1
        and set(document) == {"version", "root", "id", "entries"}
    ):
        document = {**document, "lock_timeout": 300}
    if (
        not isinstance(document, dict)
        or set(document) != {"version", "root", "id", "entries", "lock_timeout"}
        or type(document["version"]) is not int
        or document["version"] not in (1, 2)
        or document["root"] != str(root)
        or not isinstance(document["id"], str)
        or re.fullmatch(r"[0-9a-f]{32}", document["id"]) is None
        or type(document["lock_timeout"]) not in (int, float)
        or not math.isfinite(document["lock_timeout"])
        or document["lock_timeout"] < 0
        or not isinstance(document["entries"], dict)
        or not document["entries"]
    ):
        raise ValueError("invalid header")
    for path, entry in document["entries"].items():
        _validate_entry(root, path, entry)
    return document


def _validate_entry(root: Path, path: str, entry: object) -> None:
    if str(Path(path)) != path:
        raise ValueError("noncanonical path")
    _target(root, path)
    if (
        not isinstance(entry, dict)
        or set(entry) != {"before", "states"}
        or not isinstance(entry["states"], list)
    ):
        raise ValueError("invalid entry")
    before = entry["before"]
    if before is not None and (
        not isinstance(before, dict)
        or set(before) != {"data", "mode"}
        or not isinstance(before["data"], str)
        or type(before["mode"]) is not int
        or not 0 <= before["mode"] <= 0o7777
    ):
        raise ValueError("invalid previous state")
    for state in entry["states"]:
        if state is not None and (
            not isinstance(state, dict)
            or set(state) != {"sha256", "bytes", "mode"}
            or not isinstance(state["sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", state["sha256"]) is None
            or type(state["bytes"]) is not int
            or state["bytes"] < 0
            or type(state["mode"]) is not int
            or not 0 <= state["mode"] <= 0o7777
        ):
            raise ValueError("invalid produced state")
    if _state(before) not in entry["states"]:
        raise ValueError("previous state is not admitted")


def _load(root: Path) -> Publication:
    resolved = root.resolve()
    target = resolved / PATH
    _no_links(resolved, target)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"), object_pairs_hook=_unique)
        document = _validate_document(resolved, raw)
    except (ValueError, TypeError, KeyError, OSError, OverflowError) as error:
        raise repo.KbError(
            f"{PATH}: invalid recovery journal ({error}); retained", code=6
        ) from None
    return Publication(resolved, document)


def wait_timeout(root: Path = repo.ROOT) -> int | float | None:
    """Read the publisher's setting instead of a possibly partial config."""
    if not pending(root):
        return None
    try:
        timeout = _load(root).document["lock_timeout"]
        return float(timeout) if isinstance(timeout, float) else int(timeout)
    except repo.KbError:
        # The live publisher may have removed its journal during this read.
        if pending(root):
            raise
        return None


@contextmanager
def transaction(
    root: Path,
    changes: Mapping[Any, str | None],
) -> Generator[Publication | None, None, None]:
    """Keep a source journal through the caller's complete publication.

    The caller owns the KB lock. Nested writes join the existing publication,
    so name enrollment during graph sync records its previous state too.
    """
    if not changes:
        yield None
        return
    from kb import lock  # noqa: PLC0415

    lock.require_exclusive(root, "publication")
    resolved = root.resolve()
    active = _active_publications()
    held = active.get(resolved)
    if held is not None:
        held.register(changes)
        yield held
        return
    require_clean(resolved)
    publication = Publication(resolved)
    try:
        publication.register(changes)
        token = _active.set({**active, resolved: publication})
        try:
            yield publication
            publication.finish()
        finally:
            _active.reset(token)
    except OSError as error:
        raise repo.KbError(
            f"KB publication failed ({error}); inspect {PATH} with `uv run kb recover --status`",
            code=6,
        ) from error


def recover(
    root: Path = repo.ROOT,
    *,
    dry_run: bool = False,
    status: bool = False,
) -> dict[str, Any]:
    """Inspect or restore the recorded previous files under the ordinary lock."""
    from kb import compile as kb_compile  # noqa: PLC0415
    from kb import lock  # noqa: PLC0415

    with lock.held(root, recovery=True):
        if not pending(root):
            return {"id": None, "paths": [], "conflicts": []}
        publication = _load(root)
        result: dict[str, Any] = {
            "id": publication.document["id"],
            "paths": sorted(publication.document["entries"]),
            "conflicts": publication.conflicts(),
        }
        if not status:
            if result["conflicts"]:
                raise repo.KbError(
                    "recovery refuses external changes; nothing is restored:\n"
                    + "\n".join(result["conflicts"]),
                    code=3,
                )
            if not dry_run:
                try:
                    publication.restore()
                except OSError as error:
                    state = (
                        "journal retained"
                        if pending(root)
                        else "previous files restored; inspect journal status"
                    )
                    raise repo.KbError(f"recovery failed ({error}); {state}", code=6) from error
                kb_compile.cached.cache_clear()
        return result
