"""The lock that coordinates syncs, writes, and concurrent reads in a working
tree (tools/kb/SPEC.md, section 9.6).

Writer-preference turnstile:
- Exclusive callers (`shared=False`, the default) acquire `.kb/lock.queue`
  (`LOCK_EX`) then `.kb/lock` (`LOCK_EX`), publish their status JSON in
  `.kb/lock`, and release `.kb/lock` before `.kb/lock.queue`.
- Shared readers (`shared=True`) acquire `.kb/lock.queue` (`LOCK_SH`), acquire
  `.kb/lock` (`LOCK_SH`, opened strictly read-only), and immediately release
  `.kb/lock.queue` so multiple readers run concurrently while an incoming
  writer drains active readers without starving.
"""

from __future__ import annotations

import fcntl
import json
import os
import shlex
import sys
import time
import uuid
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, TypedDict

from kb import repo

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

PATH = repo.STATE / "lock"
QUEUE_PATH = repo.STATE / "lock.queue"
POLL = 0.2
_holders: ContextVar[dict[Path, _Holder] | None] = ContextVar("kb_lock_holders", default=None)
_shared: ContextVar[dict[Path, int] | None] = ContextVar("kb_lock_shared", default=None)


class _LockState(TypedDict):
    version: int
    pid: int
    token: str
    command: list[str]
    operation: str | None
    stage: str
    progress: int


@dataclass
class _WaitState:
    deadline: float
    timeout: float
    log: IO[str]
    holder: str | None = None
    observed: tuple[tuple[int, str], int] | None = None
    renewed: bool = False


def _current_holders() -> dict[Path, _Holder]:
    current = _holders.get()
    return current if current is not None else {}


def _current_shared() -> dict[Path, int]:
    current = _shared.get()
    return current if current is not None else {}


class _Holder:
    def __init__(self, handle: IO[str], timeout: float) -> None:
        self.handle = handle
        self.timeout = timeout
        self.state: _LockState = {
            "version": 1,
            "pid": os.getpid(),
            "token": uuid.uuid4().hex,
            "command": list(sys.argv),
            "operation": None,
            "stage": "",
            "progress": 0,
        }
        self.publish()

    def publish(self) -> None:
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(json.dumps(self.state) + "\n")
        self.handle.flush()

    def advance(self, operation: str | None, stage: str) -> None:
        self.state["operation"] = operation
        self.state["stage"] = stage
        self.state["progress"] = self.state["progress"] + 1
        self.publish()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    else:
        return True


def _parse_lock_state(raw: object) -> _LockState | None:
    if not isinstance(raw, dict):
        return None
    version = raw.get("version")
    pid = raw.get("pid")
    token = raw.get("token")
    command = raw.get("command")
    operation = raw.get("operation")
    stage = raw.get("stage")
    progress = raw.get("progress")
    if (
        type(version) is not int
        or version != 1
        or type(pid) is not int
        or pid <= 0
        or not isinstance(token, str)
        or not token
        or not isinstance(command, list)
        or not all(isinstance(item, str) for item in command)
        or "operation" not in raw
        or operation not in (None, "sync")
        or not isinstance(stage, str)
        or (operation == "sync" and not stage)
        or type(progress) is not int
        or progress < 0
    ):
        return None
    return {
        "version": version,
        "pid": pid,
        "token": token,
        "command": command,
        "operation": operation,
        "stage": stage,
        "progress": progress,
    }


def _status(
    handle: IO[str],
    *,
    default_empty: str = "another process (no valid lock status)",
) -> tuple[_LockState | None, str]:
    handle.seek(0)
    text = ""
    try:
        text = handle.read().strip()
        raw = json.loads(text)
    except (OSError, ValueError, TypeError):
        raw = None
    state = _parse_lock_state(raw)
    if state is None:
        if text.startswith("pid "):
            return None, text
        return None, default_empty
    if not _pid_alive(state["pid"]):
        return None, default_empty
    description = f"pid {state['pid']}: {shlex.join(state['command'])}"
    if state["operation"] == "sync":
        description += f"; graph sync: {state['stage']}"
    return state, description


def _read_status(
    path: Path,
    *,
    default_empty: str = "another process (no valid lock status)",
) -> tuple[_LockState | None, str]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return _status(handle, default_empty=default_empty)
    except OSError:
        return None, default_empty


def active_sync(root: Path | str = repo.ROOT) -> bool:
    """Whether a live exclusive holder actually holds LOCK_EX in sync mode."""
    path = Path(root) / PATH
    if not path.is_file():
        return False
    try:
        handle = _open_readonly(path)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            state, _ = _status(handle)
            return state is not None and state["operation"] == "sync"
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
            return False
    finally:
        handle.close()


def holds_exclusive(root: Path | str = repo.ROOT) -> bool:
    """Whether the current execution context already owns LOCK_EX on `root`."""
    return Path(root).resolve() in _current_holders()


def require_exclusive(root: Path | str = repo.ROOT, operation: str = "write") -> None:
    """Refuse mutating operations when the current context holds only LOCK_SH."""
    resolved = Path(root).resolve()
    if _current_shared().get(resolved, 0) > 0 and resolved not in _current_holders():
        raise repo.KbError(
            f"{operation} requires an exclusive lock on {PATH}, not a shared read lock",
            code=6,
        )


@contextmanager
def syncing(
    root: Path | str = repo.ROOT,
    stage: str = "compiling sources",
) -> Generator[Callable[[str], None], None, None]:
    """Publish graph reload stages only for the lock owned by this context.

    Each call to the yielded function records actual progress, not a timer
    heartbeat. Callers without an owned lock retain a no-op callback.
    """
    require_exclusive(root, "graph sync")
    holder = _current_holders().get(Path(root).resolve())
    if holder is None:
        yield lambda _stage: None
        return
    previous = holder.state["operation"], holder.state["stage"]
    holder.advance("sync", stage)
    try:
        yield lambda next_stage: holder.advance("sync", next_stage)
    finally:
        holder.advance(*previous)


def timeout_of(root: Path = repo.ROOT) -> float:
    raw = repo.config(root).get("lock", {}).get("timeout", 300)
    return float(raw) if isinstance(raw, (int, float)) else 300.0


def publication_timeout(root: Path | str = repo.ROOT) -> float:
    """Retain the publisher's wait setting without rereading its sources."""
    holder = _current_holders().get(Path(root).resolve())
    return holder.timeout if holder is not None else 300


@contextmanager
def cache_lock(path: Path | str) -> Generator[None, None, None]:
    """Serialize read-time cache rebuilds or read-modify-write updates on one file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.parent / f".{target.name}.lock"
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _open_readonly(path: Path) -> IO[str]:
    fd = os.open(path, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        return os.fdopen(fd, "r", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise


def _update_wait_state(
    wait: _WaitState,
    state: _LockState | None,
    description: str,
    now: float,
) -> bool:
    notice = wait.holder is None
    if state is not None:
        identity = (state["pid"], state["token"])
        if wait.observed is None or wait.observed[0] != identity:
            notice = True
            wait.observed = (identity, state["progress"])
            wait.renewed = False
        elif state["progress"] > wait.observed[1]:
            wait.observed = (identity, state["progress"])
            if state["operation"] == "sync":
                wait.deadline = now + wait.timeout
                wait.renewed = True
                notice = True
    elif description == "active reader(s)":
        wait.observed = None
        wait.renewed = False
    if (
        state is not None
        or wait.holder is None
        or description.startswith("pid ")
        or description == "active reader(s)"
    ):
        if description != wait.holder:
            notice = True
        wait.holder = description
    return notice


def _acquire(
    handle: IO[str],
    flags: int,
    status_fn: Callable[[], tuple[_LockState | None, str]],
    wait: _WaitState,
) -> None:
    """Acquire `flags` on `handle` with sync-progress deadline renewal."""
    while True:
        try:
            fcntl.flock(handle, flags | fcntl.LOCK_NB)
        except BlockingIOError:
            state, description = status_fn()
            now = time.monotonic()
            if _update_wait_state(wait, state, description, now):
                wait.log.write(f"kb: waiting for {PATH}, held by {wait.holder}\n")
                wait.log.flush()
            if now >= wait.deadline:
                reason = (
                    f"no new graph-sync progress for {wait.timeout} s"
                    if wait.renewed or (state is not None and state["operation"] == "sync")
                    else f"gave up after {wait.timeout} s"
                )
                raise repo.KbError(f"{PATH} is held by {wait.holder}; {reason}", code=7) from None
            time.sleep(POLL)
        else:
            return


def _resolve_timeout(root: Path, timeout: float | None, *, recovery: bool) -> float:
    if timeout is not None:
        return timeout
    # A pending publication may include config.toml. Do not read that
    # mixed snapshot while waiting for its writer or entering recovery.
    if recovery:
        return 30
    from kb import publication  # noqa: PLC0415

    pending_timeout = publication.wait_timeout(root)
    return float(pending_timeout) if isinstance(pending_timeout, (int, float)) else timeout_of(root)


@contextmanager
def _held_shared(
    root: Path,
    resolved: Path,
    wait: _WaitState,
    *,
    recovery: bool,
) -> Generator[None, None, None]:
    from kb import publication  # noqa: PLC0415

    path = root / PATH
    queue_path = root / QUEUE_PATH
    lock_handle: IO[str] | None = None
    queue_handle = _open_readonly(queue_path)
    try:
        _acquire(queue_handle, fcntl.LOCK_SH, lambda: _read_status(path), wait)
        try:
            lock_handle = _open_readonly(path)
            _acquire(lock_handle, fcntl.LOCK_SH, lambda: _status(lock_handle), wait)
        finally:
            fcntl.flock(queue_handle, fcntl.LOCK_UN)
    except BaseException:
        if lock_handle is not None:
            with suppress(OSError):
                fcntl.flock(lock_handle, fcntl.LOCK_UN)
            lock_handle.close()
        raise
    finally:
        queue_handle.close()

    token = _shared.set({**_current_shared(), resolved: 1})
    try:
        if not recovery:
            publication.require_clean(root)
        yield
    finally:
        _shared.reset(token)
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_UN)
        finally:
            lock_handle.close()


@contextmanager
def _held_exclusive(
    root: Path,
    resolved: Path,
    wait: _WaitState,
    *,
    recovery: bool,
) -> Generator[None, None, None]:
    from kb import publication  # noqa: PLC0415

    path = root / PATH
    queue_path = root / QUEUE_PATH
    with queue_path.open("a+", encoding="utf-8") as queue_handle:
        _acquire(queue_handle, fcntl.LOCK_EX, lambda: _read_status(path), wait)
        try:
            with path.open("a+", encoding="utf-8") as handle:
                _acquire(
                    handle,
                    fcntl.LOCK_EX,
                    lambda: _status(handle, default_empty="active reader(s)"),
                    wait,
                )
                state = _Holder(handle, wait.timeout)
                token = _holders.set({**_current_holders(), resolved: state})
                try:
                    if not recovery:
                        publication.require_clean(root)
                    yield
                finally:
                    _holders.reset(token)
                    handle.seek(0)
                    handle.truncate()
                    handle.flush()
                    fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            fcntl.flock(queue_handle, fcntl.LOCK_UN)


@contextmanager
def held(
    root: Path | str = repo.ROOT,
    timeout: float | None = None,
    log: IO[str] = sys.stderr,
    *,
    recovery: bool = False,
    shared: bool = False,
) -> Generator[None, None, None]:
    """Hold `.kb/lock` (exclusive by default, or shared read lock when `shared=True`).

    Ordinary contention and a sync without progress fail with code 7 after
    the configured timeout. Holder and stage changes are shown to waiters.
    """
    from kb import publication  # noqa: PLC0415

    root_path = Path(root)
    resolved = root_path.resolve()
    publication._no_links(resolved, resolved / PATH)  # noqa: SLF001
    publication._no_links(resolved, resolved / QUEUE_PATH)  # noqa: SLF001

    if shared:
        if resolved in _current_holders():
            if not recovery:
                publication.require_clean(root_path)
            yield
            return
        depth = _current_shared().get(resolved, 0)
        if depth > 0:
            if not recovery:
                publication.require_clean(root_path)
            token = _shared.set({**_current_shared(), resolved: depth + 1})
            try:
                yield
            finally:
                _shared.reset(token)
            return
    elif _current_shared().get(resolved, 0) > 0 and resolved not in _current_holders():
        raise repo.KbError(
            f"cannot upgrade shared lock on {PATH} in place; release the shared lock first",
            code=6,
        )

    effective_timeout = _resolve_timeout(root_path, timeout, recovery=recovery)
    (root_path / PATH).parent.mkdir(parents=True, exist_ok=True)
    wait = _WaitState(
        deadline=time.monotonic() + effective_timeout,
        timeout=effective_timeout,
        log=log,
    )
    if shared:
        with _held_shared(root_path, resolved, wait, recovery=recovery):
            yield
        return
    with _held_exclusive(root_path, resolved, wait, recovery=recovery):
        yield
