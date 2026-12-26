"""Audit JK08A tuning-editor names, categories, and visibility decisions."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from patches import map_switching

ROOT = Path(__file__).resolve().parents[2]

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

DEFAULT_SOURCE = ROOT / "defs" / "JK08A.overrides.toml"
ADDRESS_IN_NAME = re.compile(r"\(0x[0-9A-Fa-f]+\)")
VISIBLE_NAME_FRAGMENTS = ("Trustful", "scheduler counts", "(x-128)")
ALLOWED_TOP_LEVELS = {
    "Electronic Throttle Control",
    "Fuelling",
    "Ignition Timing",
    "Limiters",
    "Torque Model",
    "Variable Valve Timing",
}
NON_TUNING_TABLES = {
    "0000abba": "diagnostic-only surface with unknown verdict direction",
    "0000abfa": "diagnostic-only surface with unknown verdict direction",
    "000120f6": "stock-inactive DFCO branch",
    "0001491a": "diagnostic calculated-load publication only",
}
VALIDATION_PAIRS = (
    (
        "0000e98e",
        "000175c8",
        "Requested Torque Conversion by QH0 - Primary",
        "Requested Torque Conversion by QH0 - Validation Copy",
    ),
    (
        "00013202",
        "00018766",
        "Throttle Angle-to-Area Conversion - Primary",
        "Throttle Angle-to-Area Conversion - Validation Copy",
    ),
)


@dataclass(frozen=True)
class AuditReport:
    canonical_table_count: int
    visible_table_count: int
    hidden_table_count: int
    masked_view_count: int
    switchable_family_count: int
    categories: dict[str, int]
    hidden_non_tuning: dict[str, str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "canonical_table_count": self.canonical_table_count,
            "visible_table_count": self.visible_table_count,
            "hidden_table_count": self.hidden_table_count,
            "masked_view_count": self.masked_view_count,
            "switchable_family_count": self.switchable_family_count,
            "categories": self.categories,
            "hidden_non_tuning": self.hidden_non_tuning,
        }


def _category_parts(category: object, context: str) -> list[str]:
    if not isinstance(category, str) or not category:
        raise ValueError(f"{context}: missing category")
    parts = category.split(" / ")
    if any(not part or part.strip() != part for part in parts):
        raise ValueError(f"{context}: category path is not canonical")
    if "//" in category or "/" in "".join(parts):
        raise ValueError(f"{context}: category path uses a noncanonical separator")
    if parts[0] not in ALLOWED_TOP_LEVELS:
        raise ValueError(f"{context}: unsupported top-level category {parts[0]!r}")
    return parts


def _validate_visible_name(name: object, context: str) -> None:
    if not isinstance(name, str) or not name or name.strip() != name:
        raise ValueError(f"{context}: invalid visible name")
    if ADDRESS_IN_NAME.search(name):
        raise ValueError(f"{context}: visible name contains a storage address")
    for fragment in VISIBLE_NAME_FRAGMENTS:
        if fragment in name:
            raise ValueError(f"{context}: visible name contains presentation detail {fragment!r}")


def _collect_visible_tables(
    tables: Mapping[str, Any],
    *,
    default_emit: bool,
) -> dict[str, Mapping[str, Any]]:
    visible: dict[str, Mapping[str, Any]] = {}
    for address, presentation in tables.items():
        context = f"table.{address}"
        emitted = presentation.get("emit", default_emit)
        if not isinstance(emitted, bool):
            raise TypeError(f"{context}: emit must be Boolean")
        if not emitted:
            continue
        _validate_visible_name(presentation.get("name"), context)
        _category_parts(presentation.get("category"), context)
        visible[address] = presentation
    return visible


def _audit_masked_views(
    views: Sequence[Mapping[str, Any]],
    visible: Mapping[str, Any],
) -> None:
    for index, view in enumerate(views):
        context = f"masked_view[{index}]"
        source = str(view.get("source", "")).lower()
        if source not in visible:
            raise ValueError(f"{context}: source is not a visible table")
        _validate_visible_name(view.get("name"), context)
        _category_parts(view.get("category"), context)


def _audit_non_tuning_and_pairs(
    tables: Mapping[str, Any],
    *,
    default_emit: bool,
) -> None:
    for address, reason in NON_TUNING_TABLES.items():
        presentation = tables.get(address)
        if presentation is None:
            raise ValueError(f"table.{address}: non-tuning decision is absent")
        if presentation.get("emit", default_emit):
            raise ValueError(f"table.{address}: must remain hidden because {reason}")

    for primary, validation, primary_name, validation_name in VALIDATION_PAIRS:
        if tables[primary]["name"] != primary_name:
            raise ValueError(f"table.{primary}: primary-pair name differs")
        if tables[validation]["name"] != validation_name:
            raise ValueError(f"table.{validation}: validation-copy name differs")
        if tables[primary]["category"] != tables[validation]["category"]:
            raise ValueError(f"table.{validation}: validation-copy category differs")


def _audit_stock_calibrations() -> None:
    reg_path = ROOT / "defs" / "registries" / "stock-calibrations-34.toml"
    if not reg_path.is_file():
        return
    raw = tomllib.loads(reg_path.read_text(encoding="utf-8"))
    for entry in raw.get("table") or ():
        tid = str(entry.get("id") or "")
        _validate_visible_name(entry.get("name"), f"stock_calibration.{tid}")
        addr_7mfk = (entry.get("addr") or {}).get("7mfk")
        if addr_7mfk is not None:
            addr_key = f"{int(str(addr_7mfk), 16):08x}"
            if addr_key in NON_TUNING_TABLES:
                raise ValueError(
                    f"stock_calibration.{tid}: emits non-tuning address 0x{addr_key.upper()} "
                    f"({NON_TUNING_TABLES[addr_key]})"
                )


def _audit_switchable_families(tables: Mapping[str, Any]) -> int:
    layout = map_switching.load_layout()
    for family in layout.families:
        address = f"{family.canonical_address:08x}"
        presentation = tables.get(address)
        if presentation is None:
            raise ValueError(f"{family.key}: canonical presentation is absent")
        if family.name != presentation["name"]:
            raise ValueError(f"{family.key}: manifest and editor names differ")
    return len(layout.families)


def audit(path: Path | str = DEFAULT_SOURCE) -> AuditReport:
    path = Path(path)
    with path.open("rb") as source:
        raw = tomllib.load(source)
    default_emit = raw.get("presentation", {}).get("default_emit")
    if default_emit is not True:
        raise ValueError("presentation.default_emit must remain true")
    tables = raw.get("table")
    if not isinstance(tables, dict):
        raise TypeError("table presentation mapping is absent")

    visible = _collect_visible_tables(tables, default_emit=default_emit)
    views = raw.get("masked_view", [])
    _audit_masked_views(views, visible)
    _audit_non_tuning_and_pairs(tables, default_emit=default_emit)
    _audit_stock_calibrations()
    switchable_family_count = _audit_switchable_families(tables)

    categories = Counter(str(presentation["category"]) for presentation in visible.values())
    return AuditReport(
        canonical_table_count=len(tables),
        visible_table_count=len(visible),
        hidden_table_count=len(tables) - len(visible),
        masked_view_count=len(views),
        switchable_family_count=switchable_family_count,
        categories=dict(sorted(categories.items())),
        hidden_non_tuning=NON_TUNING_TABLES,
    )


def render_text(report: AuditReport) -> str:
    lines = [
        "JK08A tuning-editor presentation audit",
        f"Canonical tables: {report.canonical_table_count}",
        f"Visible canonical tables: {report.visible_table_count}",
        f"Hidden canonical tables: {report.hidden_table_count}",
        f"Masked views: {report.masked_view_count}",
        f"Switchable families: {report.switchable_family_count}",
        "",
        "Visible categories:",
    ]
    lines.extend(f"  {count:2}  {category}" for category, count in report.categories.items())
    lines.extend(("", "Explicit non-tuning exclusions:"))
    lines.extend(
        f"  0x{int(address, 16):05X}  {reason}"
        for address, reason in report.hidden_non_tuning.items()
    )
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit JK08A editor presentation and visibility")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--check",
        action="store_true",
        help="print one status line instead of the report and ignore --format",
    )
    args = parser.parse_args(argv)
    try:
        report = audit(args.source)
    except (OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    if args.check:
        print(
            f"status=PASS canonical={report.canonical_table_count} "
            f"visible={report.visible_table_count} "
            f"hidden={report.hidden_table_count} "
            f"masked_views={report.masked_view_count} "
            f"families={report.switchable_family_count}"
        )
        return 0
    if args.format == "json":
        json.dump(report.as_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
