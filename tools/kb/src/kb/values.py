"""Property values that Memgraph stores."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kb.model import SymbolKey

if TYPE_CHECKING:
    from collections.abc import Mapping


def value(item: Any) -> Any:  # noqa: ANN401
    """A property value that Memgraph stores: symbol keys become their key strings,
    sets become sorted lists, and empty values vanish."""
    if isinstance(item, SymbolKey):
        return item.key
    if isinstance(item, dict):
        return {
            str(key): value(entry)
            for key, entry in item.items()
            if entry is not None and entry not in ([], ())
        }
    if isinstance(item, (set, frozenset)):
        return sorted(value(entry) for entry in item)
    if isinstance(item, (list, tuple)):
        return [value(entry) for entry in item]
    return item


def properties(mapping: Mapping[str, Any]) -> dict[str, Any]:
    return {key: stored for key, stored in value(mapping).items() if stored != {}}


def hexed(item: Any) -> Any:  # noqa: ANN401
    """An address, or the addresses of a list or a table, as eight lowercase
    hexadecimal digits, the form of a symbol address."""
    if isinstance(item, bool):
        return item
    if isinstance(item, int):
        return f"{item:08x}"
    if isinstance(item, dict):
        return {key: hexed(entry) for key, entry in item.items()}
    if isinstance(item, (list, tuple)):
        return [hexed(entry) for entry in item]
    return item
