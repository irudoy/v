#!/usr/bin/env python3
"""Resolve one ROM-specific editor definition from canonical shared sources."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
import tomllib

from tools.mapkit import rom as romkit
from tools.mapkit import definition_projections
from tools import rom_sources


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
TARGET_ROM_TOKEN = "{target_rom}"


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


def _load_identities(path=DEFAULT_IDENTITIES):
    path = Path(path)
    try:
        with path.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise DefinitionTargetError(
            f"definition identity registry cannot be loaded: {path}: {error}"
        ) from error
    if set(document) != {"schema_version", "rom"}:
        raise DefinitionTargetError(
            f"{path}: expected only schema_version and rom"
        )
    if document["schema_version"] != SCHEMA_VERSION:
        raise DefinitionTargetError(
            f"{path}: unsupported schema_version {document['schema_version']!r}"
        )
    identities = document["rom"]
    if not isinstance(identities, dict) or not identities:
        raise DefinitionTargetError(f"{path}: no [rom.*] identities")
    expected = set(ROMID_FIELDS)
    for rom, row in identities.items():
        if not isinstance(row, dict) or set(row) != expected:
            actual = set(row) if isinstance(row, dict) else set()
            raise DefinitionTargetError(
                f"{path} [rom.{rom}]: fields differ; "
                f"missing={sorted(expected - actual)}; "
                f"extra={sorted(actual - expected)}"
            )
        for field in ROMID_STR_FIELDS:
            if not isinstance(row[field], str) or not row[field]:
                raise DefinitionTargetError(
                    f"{path} [rom.{rom}]: {field} must be non-empty text"
                )
        for field in ROMID_INT_FIELDS:
            if type(row[field]) is not int or row[field] <= 0:
                raise DefinitionTargetError(
                    f"{path} [rom.{rom}]: {field} must be a positive integer"
                )
    return identities


def registered_targets(identity_path=DEFAULT_IDENTITIES):
    """Return definition targets in their declared generation order."""
    return tuple(_load_identities(identity_path))


def registered_sources(
    identity_path=DEFAULT_IDENTITIES,
    inheritance_path=rom_sources.DEFAULT_REGISTRY,
):
    """Return unique canonical sources for all registered definition targets."""
    sources = []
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


def load_target(rom, identity_path=DEFAULT_IDENTITIES):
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
                raise DefinitionTargetError(
                    f"{rom}: relocated definition source must be canonical"
                )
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
    expected = romid["internalidstring"].encode("ascii")
    actual = image.data[address : address + len(expected)]
    if actual != expected:
        raise DefinitionTargetError(
            f"{rom}: stock bytes at {address:#x} are {actual!r}, "
            f"expected {expected!r}"
        )
    if romid["filesize"] != len(image.data):
        raise DefinitionTargetError(
            f"{rom}: declared filesize {romid['filesize']:#x} differs from "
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


def _materialize_target_token(value, target):
    if isinstance(value, str):
        return value.replace(TARGET_ROM_TOKEN, target)
    if isinstance(value, list):
        return [_materialize_target_token(item, target) for item in value]
    if isinstance(value, dict):
        return {
            key: _materialize_target_token(item, target)
            for key, item in value.items()
        }
    return value


def materialize_overrides(target, overrides):
    """Apply explicit target tokens and identity without rewriting provenance."""
    result = _materialize_target_token(copy.deepcopy(overrides), target.rom)
    source_comment = overrides.get("rom", {}).get("comment")
    result["rom"] = dict(target.romid)
    if source_comment is not None:
        result["rom"]["comment"] = _materialize_target_token(
            copy.deepcopy(source_comment), target.rom
        )
    return result
