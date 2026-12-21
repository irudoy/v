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

from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import json
import os
from pathlib import Path
import shlex
import sys
import time
import uuid

from kb import repo

PATH = repo.STATE / "lock"
QUEUE_PATH = repo.STATE / "lock.queue"
POLL = 0.2
_holders = ContextVar("kb_lock_holders", default={})
_shared = ContextVar("kb_lock_shared", default={})


class _Holder:
    def __init__(self, handle, timeout):
        self.handle = handle
        self.timeout = timeout
        self.state = dict(
            version=1,
            pid=os.getpid(),
            token=uuid.uuid4().hex,
            command=list(sys.argv),
            operation=None,
            stage="",
            progress=0,
        )
        self.publish()

    def publish(self):
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(json.dumps(self.state) + "\n")
        self.handle.flush()

    def advance(self, operation, stage):
        self.state.update(operation=operation, stage=stage, progress=self.state["progress"] + 1)
        self.publish()


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _status(handle, *, default_empty="another process (no valid lock status)"):
    handle.seek(0)
    text = ""
    try:
        text = handle.read().strip()
        state = json.loads(text)
    except (OSError, ValueError, TypeError):
        state = None
    if (
        not isinstance(state, dict)
        or type(state.get("version")) is not int
        or state["version"] != 1
        or type(state.get("pid")) is not int
        or state["pid"] <= 0
        or not isinstance(state.get("token"), str)
        or not state["token"]
        or not isinstance(state.get("command"), list)
        or not all(isinstance(item, str) for item in state["command"])
        or "operation" not in state
        or state["operation"] not in (None, "sync")
        or not isinstance(state.get("stage"), str)
        or state["operation"] == "sync"
        and not state["stage"]
        or type(state.get("progress")) is not int
        or state["progress"] < 0
    ):
        if text.startswith("pid "):
            return None, text
        return None, default_empty
    if not _pid_alive(state["pid"]):
        return None, default_empty
    description = f"pid {state['pid']}: {shlex.join(state['command'])}"
    if state["operation"] == "sync":
        description += f"; graph sync: {state['stage']}"
    return state, description


def _read_status(path, *, default_empty="another process (no valid lock status)"):
    try:
        with path.open("r", encoding="utf-8") as handle:
            return _status(handle, default_empty=default_empty)
    except OSError:
        return None, default_empty


def active_sync(root=repo.ROOT):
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
            return state is not None and state.get("operation") == "sync"
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
            return False
    finally:
        handle.close()


def holds_exclusive(root=repo.ROOT):
    """Whether the current execution context already owns LOCK_EX on `root`."""
    return Path(root).resolve() in _holders.get()


def require_exclusive(root=repo.ROOT, operation="write"):
    """Refuse mutating operations when the current context holds only LOCK_SH."""
    resolved = Path(root).resolve()
    if _shared.get().get(resolved, 0) > 0 and resolved not in _holders.get():
        raise repo.KbError(
            f"{operation} requires an exclusive lock on {PATH}, not a shared read lock",
            code=6,
        )


@contextmanager
def syncing(root=repo.ROOT, stage="compiling sources"):
    """Publish graph reload stages only for the lock owned by this context.

    Each call to the yielded function records actual progress, not a timer
    heartbeat. Callers without an owned lock retain a no-op callback.
    """
    require_exclusive(root, "graph sync")
    holder = _holders.get().get(Path(root).resolve())
    if holder is None:
        yield lambda stage: None
        return
    previous = holder.state["operation"], holder.state["stage"]
    holder.advance("sync", stage)
    try:
        yield lambda stage: holder.advance("sync", stage)
    finally:
        holder.advance(*previous)


def timeout_of(root=repo.ROOT):
    return repo.config(root).get("lock", {}).get("timeout", 300)


def publication_timeout(root=repo.ROOT):
    """Retain the publisher's wait setting without rereading its sources."""
    holder = _holders.get().get(Path(root).resolve())
    return holder.timeout if holder is not None else 300


@contextmanager
def cache_lock(path):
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


def _open_readonly(path):
    fd = os.open(path, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        return os.fdopen(fd, "r", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise


def _acquire(handle, flags, status_fn, timeout, log, wait_state):
    """Acquire `flags` on `handle` with sync-progress deadline renewal."""
    while True:
        try:
            fcntl.flock(handle, flags | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            state, description = status_fn()
            now = time.monotonic()
            notice = wait_state["holder"] is None
            if state is not None:
                identity = state["pid"], state["token"]
                if wait_state["observed"] is None or wait_state["observed"][0] != identity:
                    notice = True
                    wait_state["observed"] = (identity, state["progress"])
                    wait_state["renewed"] = False
                elif state["progress"] > wait_state["observed"][1]:
                    wait_state["observed"] = (identity, state["progress"])
                    if state["operation"] == "sync":
                        wait_state["deadline"] = now + timeout
                        wait_state["renewed"] = True
                        notice = True
            elif description == "active reader(s)":
                wait_state["observed"] = None
                wait_state["renewed"] = False
            if (
                state is not None
                or wait_state["holder"] is None
                or description.startswith("pid ")
                or description == "active reader(s)"
            ):
                if description != wait_state["holder"]:
                    notice = True
                wait_state["holder"] = description
            if notice:
                print(
                    f"kb: waiting for {PATH}, held by {wait_state['holder']}", file=log, flush=True
                )
            if now >= wait_state["deadline"]:
                reason = (
                    f"no new graph-sync progress for {timeout} s"
                    if wait_state["renewed"] or state is not None and state["operation"] == "sync"
                    else f"gave up after {timeout} s"
                )
                raise repo.KbError(
                    f"{PATH} is held by {wait_state['holder']}; {reason}", code=7
                ) from None
            time.sleep(POLL)


@contextmanager
def held(root=repo.ROOT, timeout=None, log=sys.stderr, *, recovery=False, shared=False):
    """Hold `.kb/lock` (exclusive by default, or shared read lock when `shared=True`).

    Ordinary contention and a sync without progress fail with code 7 after
    the configured timeout. Holder and stage changes are shown to waiters.
    """
    from kb import publication

    root = Path(root)
    resolved = root.resolve()
    publication._no_links(resolved, resolved / PATH)
    publication._no_links(resolved, resolved / QUEUE_PATH)

    if shared:
        if resolved in _holders.get():
            if not recovery:
                publication.require_clean(root)
            yield
            return
        depth = _shared.get().get(resolved, 0)
        if depth > 0:
            if not recovery:
                publication.require_clean(root)
            token = _shared.set({**_shared.get(), resolved: depth + 1})
            try:
                yield
            finally:
                _shared.reset(token)
            return
    else:
        if _shared.get().get(resolved, 0) > 0 and resolved not in _holders.get():
            raise repo.KbError(
                f"cannot upgrade shared lock on {PATH} in place; release the shared lock first",
                code=6,
            )

    if timeout is None:
        # A pending publication may include config.toml. Do not read that
        # mixed snapshot while waiting for its writer or entering recovery.
        if recovery:
            timeout = 30
        else:
            timeout = publication.wait_timeout(root)
            if timeout is None:
                timeout = timeout_of(root)

    path = root / PATH
    queue_path = root / QUEUE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    wait_state = {
        "deadline": time.monotonic() + timeout,
        "holder": None,
        "observed": None,
        "renewed": False,
    }

    if shared:
        lock_handle = None
        queue_handle = _open_readonly(queue_path)
        try:
            _acquire(
                queue_handle, fcntl.LOCK_SH, lambda: _read_status(path), timeout, log, wait_state
            )
            try:
                lock_handle = _open_readonly(path)
                _acquire(
                    lock_handle,
                    fcntl.LOCK_SH,
                    lambda: _status(lock_handle),
                    timeout,
                    log,
                    wait_state,
                )
            finally:
                fcntl.flock(queue_handle, fcntl.LOCK_UN)
        except BaseException:
            if lock_handle is not None:
                try:
                    fcntl.flock(lock_handle, fcntl.LOCK_UN)
                except OSError:
                    pass
                lock_handle.close()
            raise
        finally:
            queue_handle.close()

        token = _shared.set({**_shared.get(), resolved: 1})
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
        return

    with queue_path.open("a+", encoding="utf-8") as queue_handle:
        _acquire(queue_handle, fcntl.LOCK_EX, lambda: _read_status(path), timeout, log, wait_state)
        try:
            with path.open("a+", encoding="utf-8") as handle:
                _acquire(
                    handle,
                    fcntl.LOCK_EX,
                    lambda: _status(handle, default_empty="active reader(s)"),
                    timeout,
                    log,
                    wait_state,
                )
                state = _Holder(handle, timeout)
                token = _holders.set({**_holders.get(), resolved: state})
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
