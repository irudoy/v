"""Self-contained parser and ``VqDataPack`` loader for the VQ multi-module DTC catalog."""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

from .data_pack import VqDataPack, discover_default_data_pack

if TYPE_CHECKING:
    from collections.abc import Mapping

# Generic SAE J2012 OBD-II codes already supplied by Studio's built-in catalog.
# Under Plugin API v1.0, ``dtc_descriptions()`` is merged globally across all
# connected vehicles when ``default_enabled = True``, so omitting these codes
# prevents Nissan-specific wording (such as inverted TPS Sensor 2/1 numbering
# on P0122/P0123/P0222/P0223 or dual-MAF Bank 1 suffixes on P0101-P0103) from
# overriding generic SAE descriptions on non-Nissan ECUs. All 306/306 exact
# Nissan ECM descriptions remain intact in ``dtc_descriptions_for_target()``.
STUDIO_BUILTIN_GENERIC_SAE_CODES: frozenset[str] = frozenset(
    {
        "P0011",
        "P0014",
        "P0021",
        "P0024",
        "P0031",
        "P0037",
        "P0051",
        "P0057",
        "P0101",
        "P0102",
        "P0103",
        "P0107",
        "P0108",
        "P0112",
        "P0113",
        "P0117",
        "P0118",
        "P0122",
        "P0123",
        "P0128",
        "P0130",
        "P0137",
        "P0138",
        "P0139",
        "P0150",
        "P0157",
        "P0158",
        "P0159",
        "P0171",
        "P0172",
        "P0174",
        "P0175",
        "P0222",
        "P0223",
        "P0300",
        "P0301",
        "P0302",
        "P0303",
        "P0304",
        "P0305",
        "P0306",
        "P0327",
        "P0328",
        "P0332",
        "P0335",
        "P0340",
        "P0345",
        "P0420",
        "P0430",
        "P0441",
        "P0442",
        "P0443",
        "P0455",
        "P0456",
        "P0500",
        "P0505",
        "P0507",
        "P0562",
        "P0563",
        "P0603",
        "P0605",
        "P0700",
        "U0100",
        "U0101",
    }
)


def _validate_str_map(raw: object, label: str) -> Mapping[str, str]:
    if not isinstance(raw, dict):
        raise TypeError(f"DTC catalog {label} must be a JSON object")
    cleaned: dict[str, str] = {}
    for code, title in raw.items():
        if not isinstance(code, str) or not code.strip():
            raise ValueError(f"DTC catalog {label} contains invalid code {code!r}")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"DTC catalog {label}[{code!r}] must be a non-empty string")
        cleaned[code.strip().upper()] = title.strip()
    return MappingProxyType(cleaned)


def parse_dtc_catalog(
    doc: Mapping[str, object],
) -> tuple[Mapping[str, Mapping[str, str]], Mapping[str, str]]:
    """Validate a decoded ``vq-dtc-catalog.json`` mapping -> ``(by_target, flat_safe)``."""
    schema_version = doc.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        raise ValueError(f"unsupported DTC catalog schema_version {schema_version!r}")

    raw_targets = doc.get("targets")
    if not isinstance(raw_targets, dict) or not raw_targets:
        raise ValueError("DTC catalog must contain a non-empty 'targets' mapping")
    by_target: dict[str, Mapping[str, str]] = {}
    for target_id, mapping in raw_targets.items():
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError(f"invalid target_id {target_id!r} in DTC catalog")
        by_target[target_id.strip()] = _validate_str_map(mapping, f"targets[{target_id!r}]")

    raw_order = doc.get("flat_priority_order")
    if not isinstance(raw_order, list) or not all(isinstance(x, str) for x in raw_order):
        raise ValueError("DTC catalog 'flat_priority_order' must be a list of target ids")
    order = [tid.strip() for tid in raw_order]
    if set(order) != set(by_target):
        raise ValueError("DTC catalog 'flat_priority_order' must match 'targets' keys exactly")

    extra = _validate_str_map(doc.get("extra_flat_descriptions", {}), "extra_flat_descriptions")

    flat: dict[str, str] = {}
    for target_id in reversed(order):
        flat.update(by_target[target_id])
    for code, title in extra.items():
        flat.setdefault(code, title)
    for generic_code in STUDIO_BUILTIN_GENERIC_SAE_CODES:
        flat.pop(generic_code, None)

    return MappingProxyType(by_target), MappingProxyType(flat)


def load_dtc_catalog(
    data_pack: VqDataPack | None = None,
) -> tuple[Mapping[str, Mapping[str, str]], Mapping[str, str]]:
    """Load and validate ``(by_target, flat_safe)`` from ``data_pack`` (or default discovery)."""
    pack = data_pack if data_pack is not None else discover_default_data_pack()
    doc = pack.load_dtc_catalog()
    if doc is None:
        raise FileNotFoundError(
            "unable to locate vq-dtc-catalog.json in VqDataPack or repository defs/diagnostics/"
        )
    return parse_dtc_catalog(doc)


def dtc_descriptions_by_target(
    data_pack: VqDataPack | None = None,
) -> Mapping[str, Mapping[str, str]]:
    """Return immutable per-target DTC description maps keyed by diagnostic target id."""
    return load_dtc_catalog(data_pack)[0]


def flat_dtc_descriptions(
    data_pack: VqDataPack | None = None,
) -> Mapping[str, str]:
    """Return immutable merged flat DTC descriptions safe for Plugin API v1.0 global merge."""
    return load_dtc_catalog(data_pack)[1]


__all__ = [
    "STUDIO_BUILTIN_GENERIC_SAE_CODES",
    "dtc_descriptions_by_target",
    "flat_dtc_descriptions",
    "load_dtc_catalog",
    "parse_dtc_catalog",
]
