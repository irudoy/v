"""Self-contained loader for the tracked VQ HR/VHR multi-module DTC description catalog."""

from __future__ import annotations

import json
import os
import zipfile
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

_DTC_CATALOG_FILENAME = "vq-dtc-catalog.json"
_DTC_CATALOG_ZIP_MEMBER = f"data/{_DTC_CATALOG_FILENAME}"
_REPO_DTC_CATALOG_REL = Path("defs") / "diagnostics" / _DTC_CATALOG_FILENAME
_DATA_PACK_ENV_VAR = "NULZ_VQ_DATA_PACK"


def _read_from_zip(archive: Path) -> dict[str, Any] | None:
    if not archive.is_file():
        return None
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            names = set(zf.namelist())
            for member in (_DTC_CATALOG_ZIP_MEMBER, _DTC_CATALOG_FILENAME):
                if member in names:
                    raw = json.loads(zf.read(member).decode("utf-8"))
                    if isinstance(raw, dict):
                        return raw
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return None


def _read_from_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"{path}: DTC catalog root must be a JSON object")
    return raw


def _find_enclosing_zip(file_path: Path) -> Path | None:
    for parent in (file_path, *file_path.parents):
        if parent.suffix.lower() == ".zip" and parent.is_file():
            return parent
    return None


def _read_env_override() -> dict[str, Any] | None:
    env_override = os.environ.get(_DATA_PACK_ENV_VAR, "").strip()
    if not env_override:
        return None
    override_path = Path(env_override).expanduser()
    if override_path.is_dir():
        return _read_from_file(override_path / _DTC_CATALOG_FILENAME)
    if override_path.suffix.lower() == ".zip":
        return _read_from_zip(override_path)
    return None


def _discover_catalog_document() -> dict[str, Any]:
    env_doc = _read_env_override()
    if env_doc is not None:
        return env_doc

    here = Path(__file__).resolve()
    plugin_dir = here.parent
    bundled = _read_from_file(plugin_dir / "data" / _DTC_CATALOG_FILENAME)
    if bundled is not None:
        return bundled

    enclosing_zip = _find_enclosing_zip(here)
    if enclosing_zip is not None:
        zip_doc = _read_from_zip(enclosing_zip)
        if zip_doc is not None:
            return zip_doc

    for ancestor in plugin_dir.parents:
        candidate = ancestor / _REPO_DTC_CATALOG_REL
        repo_doc = _read_from_file(candidate)
        if repo_doc is not None:
            return repo_doc

    raise FileNotFoundError(
        f"unable to locate {_DTC_CATALOG_FILENAME} in bundled data/ or repository defs/diagnostics/"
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


@lru_cache(maxsize=1)
def load_dtc_catalog() -> tuple[Mapping[str, Mapping[str, str]], Mapping[str, str]]:
    """Load and validate ``(by_target, flat_merged)`` immutable DTC description maps."""
    doc = _discover_catalog_document()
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

    return MappingProxyType(by_target), MappingProxyType(flat)


def dtc_descriptions_by_target() -> Mapping[str, Mapping[str, str]]:
    """Return immutable per-target DTC description maps keyed by diagnostic target id."""
    return load_dtc_catalog()[0]


def flat_dtc_descriptions() -> Mapping[str, str]:
    """Return the immutable merged flat DTC map (Plugin API v1.0 compatibility)."""
    return load_dtc_catalog()[1]


__all__ = [
    "dtc_descriptions_by_target",
    "flat_dtc_descriptions",
    "load_dtc_catalog",
]
