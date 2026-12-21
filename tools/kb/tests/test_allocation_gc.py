"""Independent allocation phases preserve caller state and native model lifetimes."""

import gc
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest
from kb.allocation import allocation_phase

from kb import checks, write
from kb import compile as kb_compile


@pytest.mark.parametrize("phase", ["compile", "checks"])
@pytest.mark.parametrize("collecting", [False, True])
@pytest.mark.parametrize("failure", [False, True])
def test_original_phase_callbacks_and_exceptions_restore_caller_state(
    monkeypatch, tmp_path, phase, collecting, failure
):
    original_mode, thresholds = gc.isenabled(), gc.get_threshold()
    calls = []
    error = ValueError("controlled allocation failure")

    def callback(*args, **kwargs):
        assert gc.isenabled() == bool(calls)
        calls.append((args, kwargs))
        gc.enable()
        if failure:
            raise error

    def prohibited():
        pytest.fail("allocation changes the caller frozen generation")

    monkeypatch.setattr(gc, "freeze", prohibited)
    monkeypatch.setattr(gc, "unfreeze", prohibited)
    if phase == "compile":
        callback_target = SimpleNamespace(
            finish=SimpleNamespace,
            config={},
            overlay={},
            generated={},
            functions={},
            spaces={},
        )

        def builder(root, overlay):
            callback(root, overlay)
            return callback_target

        monkeypatch.setattr(kb_compile, "builder_of", builder)
        monkeypatch.setattr(kb_compile.names, "read", lambda root, overlay: [])
        monkeypatch.setattr(kb_compile.names, "assign", lambda model, rows: None)

        def invoke():
            return kb_compile.build(Path("fixture-root"), {"example": "text"}, ())

        expected = [((Path("fixture-root"), {"example": "text"}), {})]
    else:

        class Model:
            root = tmp_path
            links = ()
            symbols: ClassVar[Any] = {}

        model = Model()
        monkeypatch.setattr(checks, "CHECKS", {"controlled": lambda model: callback(model) or []})
        monkeypatch.setattr(checks, "audit", lambda model, sections: {})

        def invoke():
            return write._issues(cast("Any", model))

        expected = [((model,), {})]

    try:
        (gc.enable if collecting else gc.disable)()
        if failure:
            with pytest.raises(ValueError) as caught:
                invoke()
            assert caught.value is error
        else:
            invoke()
        assert calls
        assert calls == expected
        assert gc.isenabled() == collecting
        assert gc.get_threshold() == thresholds
    finally:
        (gc.enable if original_mode else gc.disable)()


def test_nested_phases_restore_each_callers_mode_and_release_temporary_cycles():
    original_mode = gc.isenabled()

    class Node:
        self: Any

    @allocation_phase
    def inner():
        assert not gc.isenabled()
        node = Node()
        node.self = node
        return weakref.ref(node)

    @allocation_phase
    def outer():
        reference = inner()
        assert not gc.isenabled()
        return reference

    try:
        gc.enable()
        reference = outer()
        assert gc.isenabled()
        gc.collect()
        assert reference() is None
    finally:
        (gc.enable if original_mode else gc.disable)()


def test_overlapping_thread_requests_preserve_the_callers_enabled_mode():
    original_mode = gc.isenabled()
    first_entered, second_requested, second_entered = Event(), Event(), Event()
    release_first, release_second = Event(), Event()

    @allocation_phase
    def phase(first):
        assert not gc.isenabled()
        (first_entered if first else second_entered).set()
        assert (release_first if first else release_second).wait(timeout=5)

    def second():
        second_requested.set()
        phase(False)

    try:
        gc.enable()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(phase, True)
            assert first_entered.wait(timeout=5)
            other = pool.submit(second)
            assert second_requested.wait(timeout=5)
            second_entered.wait(timeout=0.1)
            release_first.set()
            first.result(timeout=5)
            release_second.set()
            other.result(timeout=5)
        assert gc.isenabled()
    finally:
        release_first.set()
        release_second.set()
        (gc.enable if original_mode else gc.disable)()
