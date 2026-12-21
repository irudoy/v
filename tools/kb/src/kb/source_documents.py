"""Immutable in-memory encodings of independent source documents."""

from __future__ import annotations

import marshal
import pickle
import tomllib
from typing import Any, cast

TOML_LOADS = tomllib.loads


def freeze(document: object, *, native: bool = False) -> bytes:
    """Encode a successful parse; native TOML dates retain pickle."""
    if native:
        try:
            return marshal.dumps(cast("Any", document), 4)
        except ValueError:
            pass
    return pickle.dumps(document, protocol=pickle.HIGHEST_PROTOCOL)


def thaw(packed: bytes) -> dict[str, Any]:
    """Return separate mutable containers without copying the encoding."""
    if packed[:1] == b"\x80":
        return pickle.loads(packed)  # noqa: S301
    return marshal.loads(packed)  # noqa: S302
