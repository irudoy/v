"""Bound automatic collection to the boundaries of synchronous allocation."""

from __future__ import annotations

import gc
from functools import wraps
from threading import RLock
from typing import TYPE_CHECKING, ParamSpec, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable

_LOCK = RLock()
_P = ParamSpec("_P")
_R = TypeVar("_R")


def allocation_phase(function: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run one independent phase with automatic GC paused, then restore its caller."""

    @wraps(function)
    def call(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _LOCK:
            collecting = gc.isenabled()
            gc.disable()
            try:
                return function(*args, **kwargs)
            finally:
                (gc.enable if collecting else gc.disable)()

    return call
