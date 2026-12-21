"""Shared presentation policy for generated ECU definitions."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

CATEGORY_CONFIDENCE_SUFFIX = re.compile(r"(?: \((?:traced|candidate)\))+$")
CATEGORY_PATH_SEPARATOR = " / "


def category_name(category: object) -> str:
    """Return a functional category without confidence annotations."""
    return CATEGORY_CONFIDENCE_SUFFIX.sub("", str(category))


def row_labelled(calibration: Mapping[str, Any], override: Mapping[str, Any]) -> bool:
    """Whether a direct row-major map has a graph column axis and declared row labels.

    The ROM array indexes the columns (axis_y, the X axis of both editors),
    and the presentation declares one static_axis_y label per row. A map
    without both declarations, including a two-dimensional map with one
    recovered axis of an interpolated pair, does not take this form.
    """
    return bool(
        calibration["dims"] == 2
        and calibration["family"] == "direct-row-major"
        and not calibration["axis_x"]
        and len(calibration["axis_y"]) == 1
        and "static_axis_x" not in override
        and len(override.get("static_axis_y", [])) == calibration["height"]
    )
