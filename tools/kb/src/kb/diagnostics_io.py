"""Pure-stdlib I/O and identifier helpers shared by the diagnostic corpus loaders."""

from __future__ import annotations

import csv
import json
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

DTC_RE = re.compile(r"\b([PBCU][0-9A-F]{4})\b", re.IGNORECASE)
DTC_RANGE_RE = re.compile(
    r"\b([PBCU])([0-9A-F]{4})\s*(?:-|TO)\s*(?:[PBCU])?([0-9A-F]{4})\b",
    re.IGNORECASE,
)
HEX_RE = re.compile(r"^(?:0x)?[0-9a-fA-F]+$")


class CatalogError(ValueError):
    """A source projection violates its deterministic contract."""


def slug(value: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    if not result:
        raise CatalogError(f"value has no stable slug: {value!r}")
    return result


def extract_dtc_codes(text: str) -> list[str]:
    """Return normalized codes, expanding short same-prefix ranges."""
    codes = {match.group(1).upper() for match in DTC_RE.finditer(text)}
    for match in DTC_RANGE_RE.finditer(text):
        prefix = match.group(1).upper()
        start = int(match.group(2), 16)
        end = int(match.group(3), 16)
        if end < start or end - start > 64:
            continue
        codes.update(f"{prefix}{value:04X}" for value in range(start, end + 1))
    return sorted(codes)


def normalize_hex(value: str, *, even: bool = True) -> str:
    result = value.strip().lower()
    result = result.removeprefix("0x")
    result = re.sub(r"[\s:_-]", "", result)
    if not result or not HEX_RE.fullmatch(result):
        raise CatalogError(f"invalid hexadecimal value: {value!r}")
    if even and len(result) % 2:
        result = "0" + result
    return result


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def read_jsonl(path: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as error:
                raise CatalogError(f"{path}:{number}: {error}") from error
            if not isinstance(parsed, dict):
                raise CatalogError(f"{path}:{number}: expected a JSON object")
            rows.append({str(key): value for key, value in parsed.items()})
    return rows
