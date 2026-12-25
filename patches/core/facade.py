"""PEP 562 lazy re-export helper for public firmware feature facades."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


def resolve_facade(
    package: str,
    name: str,
    exports: Mapping[str, tuple[str, str]],
) -> object:
    """Resolve one public facade symbol lazily to avoid cross-layer import cycles."""
    target = exports.get(name)
    if target is None:
        raise AttributeError(f"module {package!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)
