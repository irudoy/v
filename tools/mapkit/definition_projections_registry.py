"""Registry loading and stock-image hash binding for relocated definition projections."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from pathlib import Path
import re
import tomllib

from tools.mapkit import rom as romkit


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REGISTRY = ROOT / "defs" / "definition-projections.toml"
ADDRESS_FIELDS = (
    "entity",
    "source",
    "target",
    "variant",
    "status",
    "sites",
    "function_kinds",
    "evidence",
)
PROJECTION_FIELDS = frozenset(
    {
        "source",
        "source_sha256",
        "target_sha256",
        "addresses",
        "checksum",
        "map_switching",
        "rolling_launch",
        "comment",
        "evidence",
    }
)
ENTITIES = frozenset({"Map", "Axis"})
STATUS_HOMOLOGOUS = "homologous"
MAPPED_STATUSES = frozenset({STATUS_HOMOLOGOUS, "reviewed-target"})
STATUS_UNSUPPORTED = "unsupported"
ADDRESS_RE = re.compile(r"^[0-9a-f]{8}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SWITCH_NAMES = {
    "developer_immobilizer": "Developer Immobilizer",
    "cruise_control_switch": "Cruise Control Switch",
}
# The switches whose first state is the stock bytes of every relocated target.
STOCK_FIRST_STATE_SWITCHES = frozenset(
    {"developer_immobilizer", "cruise_control_switch"}
)


class DefinitionProjectionError(ValueError):
    """Raised when a relocated definition projection is not exact or complete."""


@dataclass(frozen=True)
class AddressBinding:
    entity: str
    source: str
    target: str
    variant: str
    status: str
    sites: int
    function_kinds: str
    evidence: str

    @property
    def mapped(self):
        return self.status in MAPPED_STATUSES


@dataclass(frozen=True)
class DefinitionProjection:
    target: str
    source: str
    source_sha256: str
    target_sha256: str
    address_path: Path
    checksum: bool
    map_switching: bool
    rolling_launch: bool
    switch_addresses: tuple[tuple[str, int], ...]
    comment: str
    evidence: str
    bindings: tuple[AddressBinding, ...]

    @property
    def switch_address_by_key(self):
        return dict(self.switch_addresses)

    @property
    def unsupported_maps(self):
        return frozenset(
            binding.source
            for binding in self.bindings
            if binding.entity == "Map"
            and binding.status == STATUS_UNSUPPORTED
        )


@dataclass(frozen=True)
class AppliedAddressProjection:
    maps: dict
    axes: dict
    overrides: dict
    mapped_map_count: int
    mapped_axis_count: int
    unsupported_required_maps: tuple[str, ...]


def _read_addresses(path):
    path = Path(path)
    try:
        st = path.stat()
    except OSError as error:
        raise DefinitionProjectionError(
            f"definition correspondence cannot be read: {path}"
        ) from error
    return _read_addresses_cached(path.resolve(), st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=None)
def _read_addresses_cached(path, _mtime_ns, _size):
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            if tuple(reader.fieldnames or ()) != ADDRESS_FIELDS:
                raise DefinitionProjectionError(
                    f"{path}: header differs; expected {list(ADDRESS_FIELDS)}"
                )
            raw_rows = list(reader)
    except OSError as error:
        raise DefinitionProjectionError(
            f"definition correspondence cannot be read: {path}"
        ) from error

    bindings = []
    target_keys = set()
    source_rows = {}
    for row_number, row in enumerate(raw_rows, 2):
        context = f"{path}:{row_number}"
        if None in row or any(value is None for value in row.values()):
            raise DefinitionProjectionError(
                f"{context}: field count differs from the header"
            )
        entity = row["entity"]
        source_address = row["source"]
        target_address = row["target"]
        status = row["status"]
        if entity not in ENTITIES:
            raise DefinitionProjectionError(f"{context}: invalid entity")
        if not ADDRESS_RE.fullmatch(source_address):
            raise DefinitionProjectionError(
                f"{context}: invalid source address {source_address!r}"
            )
        if status == STATUS_UNSUPPORTED:
            if entity != "Map" or target_address or row["variant"]:
                raise DefinitionProjectionError(
                    f"{context}: only a source Map may be unsupported"
                )
        elif status in MAPPED_STATUSES:
            if not ADDRESS_RE.fullmatch(target_address):
                raise DefinitionProjectionError(
                    f"{context}: invalid target address {target_address!r}"
                )
        else:
            raise DefinitionProjectionError(
                f"{context}: unsupported status {status!r}"
            )
        try:
            sites = int(row["sites"])
        except ValueError as error:
            raise DefinitionProjectionError(
                f"{context}: sites must be decimal"
            ) from error
        if sites < 0 or not row["evidence"].strip():
            raise DefinitionProjectionError(
                f"{context}: sites or evidence is invalid"
            )

        binding = AddressBinding(
            entity=entity,
            source=source_address,
            target=target_address,
            variant=row["variant"],
            status=status,
            sites=sites,
            function_kinds=row["function_kinds"],
            evidence=row["evidence"],
        )
        key = (entity, source_address)
        source_rows.setdefault(key, []).append(binding)
        if binding.mapped:
            target_key = (entity, target_address)
            if target_key in target_keys:
                raise DefinitionProjectionError(
                    f"{context}: duplicate target {entity} {target_address}"
                )
            target_keys.add(target_key)
        bindings.append(binding)

    if not bindings:
        raise DefinitionProjectionError(f"{path}: no address bindings")
    for key, rows in source_rows.items():
        mapped = [row for row in rows if row.mapped]
        unsupported = [row for row in rows if row.status == STATUS_UNSUPPORTED]
        if mapped and unsupported:
            raise DefinitionProjectionError(
                f"{path}: {key[0]} {key[1]} is both mapped and unsupported"
            )
        if len(mapped) > 1:
            variants = [row.variant for row in mapped]
            if not all(variants) or len(set(variants)) != len(variants):
                raise DefinitionProjectionError(
                    f"{path}: duplicate source {key[0]} {key[1]} needs "
                    "unique variants"
                )
    return tuple(bindings)


def _parse_projection(target, row, path):
    context = f"{path} [projection.{target}]"
    actual = set(row) if isinstance(row, dict) else set()
    missing = PROJECTION_FIELDS - actual
    extra = actual - PROJECTION_FIELDS - {"switch"}
    if missing or extra:
        raise DefinitionProjectionError(
            f"{context}: fields differ; "
            f"missing={sorted(missing)}; extra={sorted(extra)}"
        )
    source = row["source"]
    if not isinstance(source, str) or not source or source == target:
        raise DefinitionProjectionError(f"{context}.source is invalid")
    for key in ("source_sha256", "target_sha256"):
        if not isinstance(row[key], str) or not SHA256_RE.fullmatch(row[key]):
            raise DefinitionProjectionError(f"{context}.{key} is not a SHA-256")
    for key in (
        "checksum",
        "map_switching",
        "rolling_launch",
    ):
        if type(row[key]) is not bool:
            raise DefinitionProjectionError(f"{context}.{key} must be a boolean")
    address_name = row["addresses"]
    if (
        not isinstance(address_name, str)
        or Path(address_name).parent not in (Path("."), Path("registries"))
        or not address_name.endswith(".csv")
    ):
        raise DefinitionProjectionError(
            f"{context}.addresses must name one CSV beside the registry or in registries/"
        )
    switches = row.get("switch", {})
    if not isinstance(switches, dict):
        raise DefinitionProjectionError(f"{context}.switch must be a table")
    unknown_switches = sorted(set(switches) - set(SWITCH_NAMES))
    if unknown_switches:
        raise DefinitionProjectionError(
            f"{context}.switch contains unknown keys {unknown_switches}"
        )
    switch_addresses = []
    for key, address in switches.items():
        if type(address) is not int or not 0 <= address < 0x180000:
            raise DefinitionProjectionError(
                f"{context}.switch.{key} is not a ROM address"
            )
        switch_addresses.append((key, address))
    for key in ("comment", "evidence"):
        if not isinstance(row[key], str) or not row[key].strip():
            raise DefinitionProjectionError(f"{context}.{key} is empty")
    address_path = path.parent / address_name
    return DefinitionProjection(
        target=target,
        source=source,
        source_sha256=row["source_sha256"],
        target_sha256=row["target_sha256"],
        address_path=address_path,
        checksum=row["checksum"],
        map_switching=row["map_switching"],
        rolling_launch=row["rolling_launch"],
        switch_addresses=tuple(sorted(switch_addresses)),
        comment=row["comment"].strip(),
        evidence=row["evidence"].strip(),
        bindings=_read_addresses(address_path),
    )


@lru_cache(maxsize=None)
def _load_registry_document(path, _mtime_ns, _size):
    try:
        with path.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise DefinitionProjectionError(
            f"definition projection registry cannot be loaded: {path}: {error}"
        ) from error
    if set(document) != {"schema_version", "projection"}:
        raise DefinitionProjectionError(
            f"{path}: expected only schema_version and projection"
        )
    if document["schema_version"] != 3:
        raise DefinitionProjectionError(f"{path}: unsupported schema_version")
    rows = document["projection"]
    if not isinstance(rows, dict) or not rows:
        raise DefinitionProjectionError(f"{path}: no projections")
    return rows


def load_registry(path=DEFAULT_REGISTRY):
    path = Path(path)
    try:
        st = path.stat()
    except OSError as error:
        raise DefinitionProjectionError(
            f"definition projection registry cannot be loaded: {path}: {error}"
        ) from error
    resolved = path.resolve()
    rows = _load_registry_document(resolved, st.st_mtime_ns, st.st_size)
    return {
        target: _parse_projection(target, row, path)
        for target, row in rows.items()
    }


def projection_for_rom(rom, path=DEFAULT_REGISTRY):
    """Return a relocated definition projection, or None for other ROMs."""
    return load_registry(path).get(rom)


def verify_image_binding(projection):
    """Bind a projection to exact source and target stock image hashes."""
    for rom, expected in (
        (projection.source, projection.source_sha256),
        (projection.target, projection.target_sha256),
    ):
        image = romkit.load(rom)
        actual = hashlib.sha256(image.data).hexdigest()
        if actual != expected:
            raise DefinitionProjectionError(
                f"{rom}: definition projection SHA-256 is {expected}, "
                f"stock image is {actual}"
            )
