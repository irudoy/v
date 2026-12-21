import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

import pytest
from kb.repo import KbError

from kb import lock


class LockTest(unittest.TestCase):
    def test_a_second_holder_gives_up_with_code_7_and_names_the_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with lock.held(root, timeout=5):
                self.assertEqual(json.loads((root / lock.PATH).read_text())["pid"], os.getpid())
                log = io.StringIO()
                with self.assertRaises(KbError) as refused, lock.held(root, timeout=0, log=log):
                    pass
                self.assertEqual(refused.exception.code, 7)
                self.assertIn("held by pid ", log.getvalue())
            with lock.held(root, timeout=0):
                pass
            self.assertEqual((root / lock.PATH).read_text(), "")


def virtual_time(monkeypatch, advance=lambda now: None):
    now = [0]
    monkeypatch.setattr(lock.time, "monotonic", lambda: now[0])

    def sleep(seconds):
        now[0] += 1
        advance(now[0])

    monkeypatch.setattr(lock.time, "sleep", sleep)
    return now


def test_wait_outlasts_the_limit_while_the_same_sync_makes_progress(tmp_path, monkeypatch):
    with ExitStack() as holder:
        holder.enter_context(lock.held(tmp_path, timeout=3))
        progress = holder.enter_context(lock.syncing(tmp_path, "sources"))

        def advance(now):
            if now in (2, 4, 6):
                progress(f"accesses {now}")
            if now == 8:
                holder.close()

        now = virtual_time(monkeypatch, advance)
        output = io.StringIO()
        with lock.held(tmp_path, timeout=3, log=output):
            assert now[0] == 8
        assert "graph sync: sources" in output.getvalue()
        assert "graph sync: accesses 6" in output.getvalue()
    assert (tmp_path / lock.PATH).read_text() == ""


@pytest.mark.parametrize("last_update,expired", [(None, 3), (2, 5)])
def test_a_sync_without_new_progress_keeps_the_timeout(tmp_path, monkeypatch, last_update, expired):
    with lock.held(tmp_path, timeout=3), lock.syncing(tmp_path, "stalled accesses") as progress:

        def advance(now):
            if now == last_update:
                progress("stalled accesses")

        now = virtual_time(monkeypatch, advance)
        with (
            pytest.raises(KbError, match="stalled accesses") as caught,
            lock.held(tmp_path, timeout=3, log=io.StringIO()),
        ):
            pytest.fail("the lock is still held")
        assert caught.value.code == 7
        assert now[0] == expired


@pytest.mark.parametrize("damaged", ['{"version":', b"\xff", "pid 42: kb sync"])
def test_incomplete_or_legacy_status_cannot_extend_the_wait(tmp_path, monkeypatch, damaged):
    with lock.held(tmp_path, timeout=3):
        if isinstance(damaged, bytes):
            (tmp_path / lock.PATH).write_bytes(damaged)
        else:
            (tmp_path / lock.PATH).write_text(damaged)
        now = virtual_time(monkeypatch)
        with (
            pytest.raises(KbError) as caught,
            lock.held(tmp_path, timeout=3, log=io.StringIO()),
        ):
            pytest.fail("the lock is still held")
        assert caught.value.code == 7
        assert now[0] == 3


def test_progress_of_different_holder_tokens_cannot_extend_the_wait(tmp_path, monkeypatch):
    with lock.held(tmp_path, timeout=3), lock.syncing(tmp_path):
        path = tmp_path / lock.PATH
        state = json.loads(path.read_text())

        def advance(now):
            path.write_text(json.dumps({**state, "token": f"other-{now}", "progress": now + 10}))

        now = virtual_time(monkeypatch, advance)
        with (
            pytest.raises(KbError) as caught,
            lock.held(tmp_path, timeout=3, log=io.StringIO()),
        ):
            pytest.fail("the lock is still held")
        assert caught.value.code == 7
        assert now[0] == 3


def test_an_ordinary_successor_uses_ordinary_timeout_diagnostics(tmp_path, monkeypatch):
    with ExitStack() as syncing, ExitStack() as ordinary:
        syncing.enter_context(lock.held(tmp_path, timeout=3))
        progress = syncing.enter_context(lock.syncing(tmp_path))

        def advance(now):
            if now == 2:
                progress("accesses")
            if now == 3:
                syncing.close()
                ordinary.enter_context(lock.held(tmp_path, timeout=3))

        now = virtual_time(monkeypatch, advance)
        with (
            pytest.raises(KbError, match="gave up after 3 s") as caught,
            lock.held(tmp_path, timeout=3, log=io.StringIO()),
        ):
            pytest.fail("the ordinary successor still holds the lock")
        assert caught.value.code == 7
        assert now[0] == 5
        assert "graph-sync progress" not in str(caught.value)


@pytest.mark.parametrize("ordinary", [False, True])
def test_old_counters_and_ordinary_status_cannot_renew_a_deadline(tmp_path, monkeypatch, ordinary):
    with lock.held(tmp_path, timeout=3), lock.syncing(tmp_path):
        path = tmp_path / lock.PATH
        state = json.loads(path.read_text())

        def advance(now):
            changed = (
                {"operation": None, "progress": now + 1} if ordinary else {"progress": now % 2}
            )
            path.write_text(json.dumps({**state, **changed}))

        now = virtual_time(monkeypatch, advance)
        with (
            pytest.raises(KbError) as caught,
            lock.held(tmp_path, timeout=3, log=io.StringIO()),
        ):
            pytest.fail("the lock is still held")
        assert caught.value.code == 7
        assert now[0] == 3


def test_sync_status_and_lock_are_released_after_a_loader_failure(tmp_path):
    def fail_during_sync():
        with lock.held(tmp_path, timeout=3), lock.syncing(tmp_path) as progress:
            progress("accesses")
            raise ValueError("loader failed")

    with pytest.raises(ValueError, match="loader failed"):
        fail_during_sync()
    assert (tmp_path / lock.PATH).read_text() == ""
    with lock.held(tmp_path, timeout=0):
        with lock.syncing(tmp_path):
            assert json.loads((tmp_path / lock.PATH).read_text())["operation"] == "sync"
        assert json.loads((tmp_path / lock.PATH).read_text())["operation"] is None


def test_shared_readers_run_concurrently_without_writing_lock_status(tmp_path):
    import threading

    barrier = threading.Barrier(2, timeout=3)
    errors = []

    def reader():
        try:
            with lock.held(tmp_path, timeout=3, shared=True):
                barrier.wait()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert not errors
    assert (tmp_path / lock.PATH).read_text() == ""


def test_writer_preference_turnstile_blocks_new_readers_and_prevents_starvation(tmp_path):
    import threading

    order = []
    reader1_ready = threading.Event()
    writer_waiting = threading.Event()
    release_reader1 = threading.Event()
    writer_done = threading.Event()
    errors = []

    class WaitLog(io.StringIO):
        def write(self, text):
            if "waiting for" in text:
                writer_waiting.set()
            return super().write(text)

    def reader1():
        try:
            with lock.held(tmp_path, timeout=5, shared=True):
                order.append("r1-enter")
                reader1_ready.set()
                assert release_reader1.wait(5)
                order.append("r1-exit")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def writer():
        try:
            assert reader1_ready.wait(5)
            with lock.held(tmp_path, timeout=5, log=WaitLog()):
                order.append("writer-enter")
                order.append("writer-exit")
            writer_done.set()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def reader2():
        try:
            assert writer_waiting.wait(5)
            with lock.held(tmp_path, timeout=5, shared=True, log=io.StringIO()):
                order.append("r2-enter")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=reader1)
    tw = threading.Thread(target=writer)
    t2 = threading.Thread(target=reader2)
    t1.start()
    tw.start()
    t2.start()
    assert writer_waiting.wait(5)
    # Give reader2 a moment to block on the turnstile before releasing reader1.
    lock.time.sleep(0.05)
    release_reader1.set()
    for t in (t1, tw, t2):
        t.join(5)
    assert not errors
    assert writer_done.is_set()
    assert order.index("writer-enter") < order.index("r2-enter")


def test_nested_shared_lock_reenters_without_turnstile_self_deadlock(tmp_path):
    import threading

    outer_ready = threading.Event()
    writer_waiting = threading.Event()
    nested_done = threading.Event()
    errors = []

    class WaitLog(io.StringIO):
        def write(self, text):
            if "waiting for" in text:
                writer_waiting.set()
            return super().write(text)

    def writer():
        try:
            assert outer_ready.wait(5)
            with lock.held(tmp_path, timeout=5, log=WaitLog()):
                pass
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    tw = threading.Thread(target=writer)
    tw.start()
    with lock.held(tmp_path, timeout=5, shared=True):
        outer_ready.set()
        assert writer_waiting.wait(5)
        with lock.held(tmp_path, timeout=1, shared=True):
            nested_done.set()
    tw.join(5)
    assert nested_done.is_set()
    assert not errors


def test_shared_lock_forbids_in_place_upgrade_and_syncing(tmp_path):
    with lock.held(tmp_path, timeout=3, shared=True):
        with (
            pytest.raises(KbError, match="upgrade") as upgrade,
            lock.held(tmp_path, timeout=0, shared=False),
        ):
            pass
        assert upgrade.value.code == 6
        with pytest.raises(KbError, match="exclusive") as sync_err, lock.syncing(tmp_path):
            pass
        assert sync_err.value.code == 6


def test_dead_pid_stale_status_cannot_renew_wait_and_reports_active_readers(tmp_path, monkeypatch):
    import threading

    stale_payload = json.dumps(
        {
            "version": 1,
            "pid": 99999999,
            "token": "dead-token",
            "command": ["kb", "sync"],
            "operation": "sync",
            "stage": "claims",
            "progress": 5,
        }
    )
    (tmp_path / lock.PATH).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / lock.PATH).write_text(stale_payload + "\n")
    monkeypatch.setattr(lock, "_pid_alive", lambda pid: False)
    reader_ready = threading.Event()
    release_reader = threading.Event()

    def hold_shared():
        with lock.held(tmp_path, timeout=3, shared=True):
            reader_ready.set()
            release_reader.wait(5)

    t = threading.Thread(target=hold_shared)
    t.start()
    try:
        assert reader_ready.wait(3)
        output = io.StringIO()
        with (
            pytest.raises(KbError, match="active reader\\(s\\)") as caught,
            lock.held(tmp_path, timeout=0, log=output),
        ):
            pass
        assert caught.value.code == 7
        assert "active reader(s)" in output.getvalue()
    finally:
        release_reader.set()
        t.join(5)


def test_active_sync_requires_actual_exclusive_flock_not_stale_json(tmp_path):
    stale_payload = json.dumps(
        {
            "version": 1,
            "pid": os.getpid(),
            "token": "zombie-or-reused",
            "command": ["kb", "sync"],
            "operation": "sync",
            "stage": "claims",
            "progress": 5,
        }
    )
    (tmp_path / lock.PATH).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / lock.PATH).write_text(stale_payload + "\n")
    # Even with a live PID in stale JSON, unlocked .kb/lock is NOT an active sync.
    assert lock.active_sync(tmp_path) is False
    with lock.held(tmp_path, timeout=3):
        assert lock.active_sync(tmp_path) is False
        with lock.syncing(tmp_path, "claims"):
            assert lock.active_sync(tmp_path) is True
        assert lock.active_sync(tmp_path) is False


if __name__ == "__main__":
    unittest.main()
