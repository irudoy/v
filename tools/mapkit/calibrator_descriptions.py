"""Calibrator-oriented description catalog for ROM editor definitions.

Owns the mapping from logical table, parameter, switch, and axis names to
concise, practical calibrator descriptions stored in
``defs/calibrator-descriptions.toml``, keeping reverse-engineering proof notes
isolated inside ``kb/`` and technical specifications.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import tomllib


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "defs" / "calibrator-descriptions.toml"

_MAP_SLOT_RE = re.compile(r"^Map ([1-5]) - (.+)$")
_LC_SLOT_RE = re.compile(r"^Launch Control Map ([1-5]) (.+)$")
_RI_SLOT_RE = re.compile(r"^Rotational Idle Map ([1-5]) (.+)$")

FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hex address", re.compile(r"\b0x[0-9a-fA-F]{4,}\b")),
    ("RAM address", re.compile(r"\bffff[0-9a-fA-F]{4}\b", re.IGNORECASE)),
    ("ROM address", re.compile(r"\b000[0-9a-f]{5}\b")),
    ("function symbol", re.compile(r"\bFUN[_ ][0-9a-fA-F]{4,}\b")),
    ("raw ROM read", re.compile(r"\bROM(?:8|16|32)\[")),
    ("raw RAM cast", re.compile(r"\buint(?:8|16|32)\[")),
    ("bitfield notation", re.compile(r"\.bit[0-7]\b")),
    ("relocation boilerplate", re.compile(r"\btarget-local operand\b", re.IGNORECASE)),
)


def find_hygiene_violations(text: str) -> list[str]:
    """Return any reverse-engineering proof tokens forbidden in calibrator prose."""
    hits: list[str] = []
    for label, pattern in FORBIDDEN_PATTERNS:
        match = pattern.search(text or "")
        if match is not None:
            hits.append(f"{label}: {match.group(0)!r}")
    return hits


@dataclass(frozen=True)
class CalibratorCatalog:
    tables: dict[str, str]
    switches: dict[str, str]
    axes: dict[str, str]


@lru_cache(maxsize=4)
def load_catalog(path: Path = DEFAULT_PATH) -> CalibratorCatalog:
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    if raw.get("schema_version") != 1:
        raise ValueError(f"{path}: unsupported schema_version {raw.get('schema_version')!r}")
    tables = {str(k): str(v).strip() for k, v in raw.get("table", {}).items()}
    switches = {str(k): str(v).strip() for k, v in raw.get("switch", {}).items()}
    axes = {str(k): str(v).strip() for k, v in raw.get("axis", {}).items()}
    for section_name, mapping in (("table", tables), ("switch", switches), ("axis", axes)):
        for key, text in mapping.items():
            if not text:
                raise ValueError(f"{path}: empty description for [{section_name}] {key!r}")
            violations = find_hygiene_violations(text)
            if violations:
                raise ValueError(
                    f"{path}: [{section_name}] {key!r} contains forbidden RE proof tokens: "
                    + ", ".join(violations)
                )
    return CalibratorCatalog(tables=tables, switches=switches, axes=axes)


def normalize_table_key(name: str) -> tuple[str, int | None, str | None]:
    """Normalize an editor table name into ``(catalog_key, slot_number, copy_role)``."""
    clean = " ".join((name or "").split())
    slot: int | None = None
    copy_role: str | None = None

    m_map = _MAP_SLOT_RE.match(clean)
    if m_map:
        slot = int(m_map.group(1))
        clean = m_map.group(2)

    m_lc = _LC_SLOT_RE.match(clean)
    if m_lc:
        slot = int(m_lc.group(1))
        clean = f"Launch Control Map N {m_lc.group(2)}"

    m_ri = _RI_SLOT_RE.match(clean)
    if m_ri:
        slot = int(m_ri.group(1))
        clean = f"Rotational Idle Map N {m_ri.group(2)}"

    if clean.endswith(" [stored count]"):
        clean = clean[: -len(" [stored count]")]

    if clean.endswith(" - Validation Copy"):
        copy_role = "validation"
        clean = clean[: -len(" - Validation Copy")]
    elif clean.endswith(" - Primary"):
        copy_role = "primary"
        clean = clean[: -len(" - Primary")]
    elif clean.endswith(", Second Copy"):
        copy_role = "second_copy"
        clean = clean[: -len(", Second Copy")]

    return clean, slot, copy_role


def normalize_axis_key(name: str) -> str:
    clean = " ".join((name or "").split())
    if clean.endswith(" [stored count]"):
        clean = clean[: -len(" [stored count]")]
    return clean


def table_description(
    name: str,
    *,
    fallback: str | None = None,
    strict: bool = True,
    catalog: CalibratorCatalog | None = None,
) -> str:
    """Resolve the calibrator-oriented description for a table, view, or scalar."""
    cat = load_catalog() if catalog is None else catalog
    key, slot, copy_role = normalize_table_key(name)
    template = cat.tables.get(key)
    if template is None:
        if strict:
            raise KeyError(
                f"No calibrator description registered for table {name!r} (key {key!r}) "
                f"in {DEFAULT_PATH.relative_to(ROOT)}"
            )
        return " ".join((fallback or "").split())

    text = template.replace("{slot}", str(slot)) if slot is not None else template
    if _MAP_SLOT_RE.match(" ".join((name or "").split())) and slot is not None:
        prefix = (
            f"Map {slot} slot (stock bank). "
            if slot == 1
            else f"Map {slot} slot (active with the Map Switching patch). "
        )
        text = prefix + text
    if copy_role == "validation":
        text = (
            "Validation mirror copy paired with the primary table; keep identical to "
            "avoid ECU DBW torque-monitor faults. " + text
        )
    elif copy_role == "second_copy":
        text = (
            "Second mirror copy paired with the primary table; keep identical to "
            "avoid VVEL plausibility faults. " + text
        )
    return text


def switch_description(
    name: str,
    *,
    target_rom: str = "",
    fallback: str | None = None,
    strict: bool = False,
    catalog: CalibratorCatalog | None = None,
) -> str:
    """Resolve the calibrator-oriented description for a Switch or BitwiseSwitch."""
    cat = load_catalog() if catalog is None else catalog
    clean = " ".join((name or "").split())
    template = cat.switches.get(clean)
    if template is not None:
        return template.replace("{target_rom}", target_rom) if target_rom else template
    if strict:
        raise KeyError(
            f"No calibrator description registered for switch {name!r} "
            f"in {DEFAULT_PATH.relative_to(ROOT)}"
        )
    return " ".join((fallback or "").split())


def axis_description(
    name: str,
    *,
    fallback: str = "",
    strict: bool = True,
    catalog: CalibratorCatalog | None = None,
) -> str:
    """Resolve the calibrator-oriented description for a ROM or static axis."""
    cat = load_catalog() if catalog is None else catalog
    key = normalize_axis_key(name)
    text = cat.axes.get(key)
    if text is None:
        # Try stripping unit brackets like " [degC]" or " [RPM]" as a secondary match.
        stripped = re.sub(r"\s+\[[^\]]+\]$", "", key)
        text = cat.axes.get(stripped)
    if text is None:
        if strict:
            raise KeyError(
                f"No calibrator description registered for axis {name!r} (key {key!r}) "
                f"in {DEFAULT_PATH.relative_to(ROOT)}"
            )
        return " ".join((fallback or "").split())
    return text
