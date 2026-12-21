"""Resolve one ROM-specific editor definition from canonical shared sources."""

from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tools import rom_sources
from tools.mapkit import definition_projections
from tools.mapkit import rom as romkit

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_IDENTITIES = ROOT / "defs" / "rom-identities.toml"
SCHEMA_VERSION = 2
ROMID_STR_FIELDS = (
    "xmlid",
    "internalidstring",
    "ecuid",
    "caseid",
    "make",
    "model",
    "submodel",
    "market",
    "transmission",
    "memmodel",
    "endian",
)
ROMID_INT_FIELDS = (
    "internalidaddress",
    "filesize",
)
ROMID_FIELDS = (
    "xmlid",
    "internalidaddress",
    "internalidstring",
    "ecuid",
    "caseid",
    "make",
    "model",
    "submodel",
    "market",
    "transmission",
    "memmodel",
    "endian",
    "filesize",
)
TARGET_ROM_TOKEN = "{target_rom}"  # noqa: S105


class DefinitionTargetError(ValueError):
    """Raised when a target identity or inheritance binding is invalid."""


@dataclass(frozen=True)
class DefinitionTarget:
    rom: str
    source: str
    source_model: rom_sources.SourceModel
    definition_projection: definition_projections.DefinitionProjection | None
    romid: dict[str, str | int]
    image: romkit.Image


def _validate_identity_row(path: Path, rom: str, row: object) -> dict[str, str | int]:
    expected = set(ROMID_FIELDS)
    if not isinstance(row, dict) or set(row) != expected:
        actual = set(row) if isinstance(row, dict) else set()
        raise DefinitionTargetError(
            f"{path} [rom.{rom}]: fields differ; "
            f"missing={sorted(expected - actual)}; "
            f"extra={sorted(actual - expected)}"
        )
    validated: dict[str, str | int] = {}
    for field in ROMID_STR_FIELDS:
        value = row[field]
        if not isinstance(value, str) or not value:
            raise DefinitionTargetError(f"{path} [rom.{rom}]: {field} must be non-empty text")
        validated[field] = value
    for field in ROMID_INT_FIELDS:
        value = row[field]
        if type(value) is not int or value <= 0:
            raise DefinitionTargetError(f"{path} [rom.{rom}]: {field} must be a positive integer")
        validated[field] = value
    return validated


def _load_identities(path: Path | str = DEFAULT_IDENTITIES) -> dict[str, dict[str, str | int]]:
    path = Path(path)
    try:
        with path.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise DefinitionTargetError(
            f"definition identity registry cannot be loaded: {path}: {error}"
        ) from error
    if set(document) != {"schema_version", "rom"}:
        raise DefinitionTargetError(f"{path}: expected only schema_version and rom")
    if document["schema_version"] != SCHEMA_VERSION:
        raise DefinitionTargetError(
            f"{path}: unsupported schema_version {document['schema_version']!r}"
        )
    identities = document["rom"]
    if not isinstance(identities, dict) or not identities:
        raise DefinitionTargetError(f"{path}: no [rom.*] identities")
    return {
        str(rom): _validate_identity_row(path, str(rom), row) for rom, row in identities.items()
    }


def registered_targets(identity_path: Path | str = DEFAULT_IDENTITIES) -> tuple[str, ...]:
    """Return definition targets in their declared generation order."""
    return tuple(_load_identities(identity_path))


def registered_sources(
    identity_path: Path | str = DEFAULT_IDENTITIES,
    inheritance_path: Path | str = rom_sources.DEFAULT_REGISTRY,
) -> tuple[str, ...]:
    """Return unique canonical sources for all registered definition targets."""
    sources: list[str] = []
    for rom in registered_targets(identity_path):
        projection = definition_projections.projection_for_rom(rom)
        source = (
            projection.source
            if projection is not None
            else rom_sources.resolve(rom, path=inheritance_path).source
        )
        if source not in sources:
            sources.append(source)
    return tuple(sources)


def load_target(rom: str, identity_path: Path | str = DEFAULT_IDENTITIES) -> DefinitionTarget:
    """Load and bind one target to its stock image and canonical source."""
    identities = _load_identities(identity_path)
    if rom not in identities:
        raise DefinitionTargetError(f"no editor identity is registered for {rom}")
    try:
        definition_projection = definition_projections.projection_for_rom(rom)
        if definition_projection is None:
            source_model = rom_sources.resolve(rom)
            rom_sources.verify_image_binding(source_model)
            source = source_model.source
        else:
            definition_projections.verify_image_binding(definition_projection)
            source_model = rom_sources.resolve(definition_projection.source)
            if source_model.inherited:
                raise DefinitionTargetError(f"{rom}: relocated definition source must be canonical")
            source = definition_projection.source
        image = romkit.load(rom)
    except (
        OSError,
        ValueError,
        rom_sources.SourceModelError,
        definition_projections.DefinitionProjectionError,
    ) as error:
        raise DefinitionTargetError(str(error)) from error

    romid = dict(identities[rom])
    if romid["xmlid"] != rom or romid["ecuid"] != f"1{rom}":
        raise DefinitionTargetError(
            f"{identity_path} [rom.{rom}]: XML or ECU identity differs from label"
        )
    address = romid["internalidaddress"]
    internal_id = romid["internalidstring"]
    filesize = romid["filesize"]
    if (
        not isinstance(address, int)
        or not isinstance(internal_id, str)
        or not isinstance(filesize, int)
    ):
        raise DefinitionTargetError(f"{identity_path} [rom.{rom}]: malformed identity field types")
    expected = internal_id.encode("ascii")
    actual = image.data[address : address + len(expected)]
    if actual != expected:
        raise DefinitionTargetError(
            f"{rom}: stock bytes at {address:#x} are {actual!r}, expected {expected!r}"
        )
    if filesize != len(image.data):
        raise DefinitionTargetError(
            f"{rom}: declared filesize {filesize:#x} differs from "
            f"stock image size {len(image.data):#x}"
        )
    return DefinitionTarget(
        rom=rom,
        source=source,
        source_model=source_model,
        definition_projection=definition_projection,
        romid=romid,
        image=image,
    )


def _materialize_target_token(value: object, target: str) -> object:
    if isinstance(value, str):
        return value.replace(TARGET_ROM_TOKEN, target)
    if isinstance(value, list):
        return [_materialize_target_token(item, target) for item in value]
    if isinstance(value, dict):
        return {key: _materialize_target_token(item, target) for key, item in value.items()}
    return value


def materialize_overrides(
    target: DefinitionTarget,
    overrides: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply explicit target tokens and identity without rewriting provenance."""
    result: dict[str, Any] = {
        key: _materialize_target_token(copy.deepcopy(item), target.rom)
        for key, item in overrides.items()
    }
    source_comment = overrides.get("rom", {}).get("comment")
    rom_section: dict[str, Any] = dict(target.romid)
    if source_comment is not None:
        rom_section["comment"] = _materialize_target_token(
            copy.deepcopy(source_comment), target.rom
        )
    result["rom"] = rom_section
    return result
