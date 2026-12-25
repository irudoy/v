"""CLI wrapper for the external vendor vocabulary loader (`kb.vendor_graph`)."""

from __future__ import annotations

from kb.vendor_graph import (
    CATALOG,
    FACTS,
    KINDS,
    ORIGINS,
    ROOT,
    ROOT_PATH,
    build_entries,
    build_facts,
    check,
    load,
    num,
    read,
)

__all__ = [
    "CATALOG",
    "FACTS",
    "KINDS",
    "ORIGINS",
    "ROOT",
    "ROOT_PATH",
    "build_entries",
    "build_facts",
    "check",
    "load",
    "main",
    "num",
    "read",
]


def main() -> None:
    raise SystemExit("This layer belongs to the kb compiler; use `uv run kb sync`.")


if __name__ == "__main__":
    main()
