"""Exact read-only comparisons through the diagnostic production writers."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import projection_check  # noqa: E402
from tools.diagnostics.catalog import CatalogError  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Callable

_T = TypeVar("_T")


def check(output: Path, catalog: _T, write: Callable[[Path, _T], None]) -> None:
    """Re-render CSV/JSONL outputs outside their destination and compare bytes."""
    with tempfile.TemporaryDirectory(prefix="vq-diagnostic-check-") as directory:
        rendered = Path(directory)
        write(rendered, catalog)
        expected = {path.name: path.read_bytes() for path in rendered.iterdir()}
        try:
            projection_check.compare(
                expected,
                output,
                ("*.csv", "fragments.jsonl"),
                regenerate="rerun the same importer without --check",
            )
        except ValueError as error:
            raise CatalogError(str(error)) from None
