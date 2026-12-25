"""Census-correspondence ledger I/O, entity extraction, and stock-bound validation."""

from __future__ import annotations

import csv
import io
import re
import tomllib
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from romcore import rom_homology

from kb import repo

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

LEDGER_FIELDS = (
    "kind",
    "target",
    "geometry",
    "status",
    "source",
    "source_geometry",
    "method",
    "bytes_equal",
    "note",
)
STATUSES = ("homolog", "ambiguous", "unpaired")
METHODS = ("aligned-reference", "unique-exact-content", "published-registry")
UNPAIRED_NOTES = ("flat-content", "duplicate-content", "no-content-match")
ELEMENT_BYTES = {"uint8": 1, "uint16": 2}

_ADDRESS_RE = re.compile(r"^[0-9a-f]{8}$")
_INTERP_FIELDS = (
    "family",
    "kernel",
    "wrapper",
    "width",
    "height",
    "step",
    "storagetype",
    "axistype_x",
    "axistype_y",
)
_CENSUS_REQUIRED = {
    "kernel",
    "wrapper",
    "accessor",
    "callsite",
    "df_r4",
    "df_r5",
    "df_r6",
    "branch",
}
_DEFINITION_ADDRESS_FILES = {
    "1EK7A": "JK08A-1EK7A.definition-addresses.csv",
    "1ND0A": "JK08A-1ND.definition-addresses.csv",
    "1ND3B": "JK08A-1ND.definition-addresses.csv",
    "1ME3B": "JK08A-1ME3B.definition-addresses.csv",
    "JK78C": "JK08A-JK78C.definition-addresses.csv",
}


class CensusHomologyError(ValueError):
    """The census inputs or the tracked ledger are inconsistent."""


def _map_geometry(entry: Mapping[str, str]) -> str:
    width = int(entry["width"])
    height = int(entry["height"]) if entry["height"] else 1
    if entry["family"] == "implicit":
        step = int(entry["step"])
        storage = "uint16" if (width - 1) * step >= 256 else "uint8"
        return f"{width}x{height}:{storage}:step{step}"
    if entry["family"] == "implicit-2d":
        return f"{width}x{height}:{entry['storagetype']}:step{int(entry['step'])}"
    return f"{width}x{height}:{entry['storagetype']}"


def geometry_bytes(geometry: str) -> int:
    """Return the stored size of the largest reading of an entity."""
    sizes: list[int] = []
    for item in geometry.split("|"):
        parts = item.split(":")
        try:
            cells = 1
            for factor in parts[0].split("x"):
                cells *= int(factor)
            sizes.append(cells * ELEMENT_BYTES[parts[1]])
        except (IndexError, KeyError, ValueError) as error:
            raise CensusHomologyError(f"invalid geometry {geometry!r}") from error
    return max(sizes)


def _read_interp(path: str | Path) -> list[dict[str, str]]:
    resolved = Path(path)
    try:
        with resolved.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            if tuple(reader.fieldnames or ()) != _INTERP_FIELDS:
                raise CensusHomologyError(
                    f"{resolved}: header {reader.fieldnames}; expected {list(_INTERP_FIELDS)}"
                )
            rows = [{str(k): str(v) for k, v in row.items()} for row in reader]
    except OSError as error:
        raise CensusHomologyError(f"interpolation registry cannot be read: {resolved}") from error
    seen: set[str] = set()
    for row_number, row in enumerate(rows, 2):
        context = f"{resolved}:{row_number}"
        for field in ("kernel", "wrapper"):
            if not _ADDRESS_RE.fullmatch(row[field]):
                raise CensusHomologyError(f"{context}: invalid {field}")
        if row["wrapper"] in seen:
            raise CensusHomologyError(f"{context}: duplicate wrapper {row['wrapper']}")
        seen.add(row["wrapper"])
    if not rows:
        raise CensusHomologyError(f"{resolved}: no interpolation entries")
    return rows


def _read_census(
    export_dir: str | Path,
    kernel: str,
    cache: dict[Path, list[dict[str, str]]],
) -> list[dict[str, str]]:
    path = Path(export_dir) / f"accessors.{int(kernel, 16):x}.csv"
    if path in cache:
        return cache[path]
    try:
        with path.open(newline="", encoding="utf-8") as source:
            rows = [{str(k): str(v) for k, v in row.items()} for row in csv.DictReader(source)]
    except OSError as error:
        raise CensusHomologyError(f"accessor census cannot be read: {path}") from error
    header = set(rows[0]) if rows else set()
    if not header >= _CENSUS_REQUIRED:
        raise CensusHomologyError(
            f"{path}: census header lacks {sorted(_CENSUS_REQUIRED - header)}"
        )
    cache[path] = rows
    return rows


def read_entities(
    registry_path: str | Path,
    export_dir: str | Path,
    image_size: int,
) -> dict[int, tuple[str, str]]:
    """Return {address: (kind, geometry)} for every registered ROM operand."""
    registry = _read_interp(registry_path)
    found_kinds: defaultdict[int, set[str]] = defaultdict(set)
    found_geometry: defaultdict[int, set[tuple[str, str]]] = defaultdict(set)
    cache: dict[Path, list[dict[str, str]]] = {}
    for entry in registry:
        specs = [("map", "df_r4", _map_geometry(entry))]
        if entry["family"] == "explicit":
            specs.append(("axis", "df_r5", f"{entry['width']}:{entry['axistype_x']}"))
            if entry["height"]:
                specs.append(("axis", "df_r6", f"{entry['height']}:{entry['axistype_y']}"))
        for row in _read_census(export_dir, entry["kernel"], cache):
            if row["wrapper"] != entry["wrapper"]:
                continue
            for kind, field, geometry in specs:
                raw_addr = row.get(field, "")
                if not raw_addr:
                    continue
                address = int(raw_addr, 16)
                if not 0x8000 <= address < image_size:
                    continue
                found_kinds[address].add(kind)
                found_geometry[address].add((kind, geometry))
    entities: dict[int, tuple[str, str]] = {}
    for address, kinds in found_kinds.items():
        kind = "map" if "map" in kinds else "axis"
        geometry = "|".join(
            sorted(text for item_kind, text in found_geometry[address] if item_kind == kind)
        )
        entities[address] = (kind, geometry)
    return entities


def _definition_targets(rom: str, root: Path = repo.ROOT) -> dict[tuple[str, str, str], int]:
    filename = _DEFINITION_ADDRESS_FILES.get(rom)
    if filename is None:
        return {}
    path = root / "defs" / "registries" / filename
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as source:
        return {
            (str(row["entity"]), str(row["source"]), str(row["variant"])): int(
                str(row["target"]), 16
            )
            for row in csv.DictReader(source)
            if row["target"]
        }


def published_pairs(
    source_rom: str,
    target_rom: str,
    *,
    root: Path = repo.ROOT,
    native_registry: Path | None = None,
) -> dict[int, int]:
    """Return {target address: source address} of roles published for both ROMs."""
    pairs: dict[int, int] = {}
    left_defs = _definition_targets(source_rom, root)
    right_defs = _definition_targets(target_rom, root)
    for key in sorted(left_defs.keys() & right_defs.keys()):
        pairs[right_defs[key]] = left_defs[key]
    native_path = (
        native_registry
        if native_registry is not None
        else root / "defs" / "registries" / "vq37-native-tables.toml"
    )
    if not native_path.exists():
        return pairs
    with native_path.open("rb") as source:
        native = tomllib.load(source)["target"]
    if source_rom in native and target_rom in native:
        src_target = (
            native[native[source_rom]["inherits"]]
            if "inherits" in native[source_rom]
            else native[source_rom]
        )
        dst_target = (
            native[native[target_rom]["inherits"]]
            if "inherits" in native[target_rom]
            else native[target_rom]
        )
        for kind in ("table", "axis"):
            left_ids = {
                str(row["id"]): int(row["address"])
                for row in src_target.get(kind, ())
                if "address" in row
            }
            for row in dst_target.get(kind, ()):
                if "address" in row and str(row["id"]) in left_ids:
                    pairs.setdefault(int(row["address"]), left_ids[str(row["id"])])
    return pairs


def _stored(image: bytes | bytearray, address: int, geometry: str) -> bytes:
    return bytes(image[address : address + geometry_bytes(geometry)])


def entities_equal(
    images: tuple[bytes, bytes],
    source: int,
    source_geometry: str,
    target: int,
    target_geometry: str,
) -> bool:
    """Whether two entities share one geometry and its stored bytes."""
    source_image, target_image = images
    return source_geometry == target_geometry and _stored(
        source_image, source, source_geometry
    ) == _stored(target_image, target, target_geometry)


def read_ledger(path: str | Path) -> list[dict[str, str]]:
    try:
        with Path(path).open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            if tuple(reader.fieldnames or ()) != LEDGER_FIELDS:
                raise CensusHomologyError(
                    f"{path}: header {reader.fieldnames}; expected {list(LEDGER_FIELDS)}"
                )
            return [{str(k): str(v) for k, v in row.items()} for row in reader]
    except OSError as error:
        raise CensusHomologyError(f"ledger cannot be read: {path}") from error


def render_ledger(rows: Iterable[Mapping[str, str]]) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=LEDGER_FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def write_ledger(path: str | Path, rows: Iterable[Mapping[str, str]]) -> None:
    Path(path).write_text(render_ledger(rows), encoding="utf-8")


def _validate_homolog_row(
    row: Mapping[str, str],
    context: str,
    images: tuple[bytes, bytes],
    target: int,
    by_target: dict[int, int],
) -> None:
    source_image, _target_image = images
    if row["method"] not in METHODS:
        raise CensusHomologyError(f"{context}: invalid method")
    source = int(row["source"], 16)
    if source + geometry_bytes(row["source_geometry"]) > len(source_image):
        raise CensusHomologyError(f"{context}: source entity lies outside the image")
    if row["method"] != "published-registry" and row["source_geometry"] != row["geometry"]:
        raise CensusHomologyError(f"{context}: census pair differs in geometry")
    equal = entities_equal(images, source, row["source_geometry"], target, row["geometry"])
    if row["bytes_equal"] != ("yes" if equal else "no"):
        raise CensusHomologyError(f"{context}: bytes_equal differs from the images")
    if row["method"] == "unique-exact-content" and not equal:
        raise CensusHomologyError(f"{context}: content pair is not exact")
    by_target[target] = source


def _validate_ledger_row(
    row: Mapping[str, str],
    images: tuple[bytes, bytes],
    by_target: dict[int, int],
) -> None:
    _source_image, target_image = images
    context = f"target {row['target']}"
    if row["kind"] not in {"map", "axis"} or row["status"] not in STATUSES:
        raise CensusHomologyError(f"{context}: invalid kind or status")
    target = int(row["target"], 16)
    size = geometry_bytes(row["geometry"])
    if target + size > len(target_image):
        raise CensusHomologyError(f"{context}: entity lies outside the image")
    if row["status"] != "homolog":
        if row["source"] or row["source_geometry"] or row["method"] or row["bytes_equal"]:
            raise CensusHomologyError(f"{context}: unpaired row names a pair")
        if row["status"] == "unpaired" and row["note"] not in UNPAIRED_NOTES:
            raise CensusHomologyError(f"{context}: invalid note")
        return
    _validate_homolog_row(row, context, images, target, by_target)


def validate_ledger(  # noqa: PLR0913
    rows: Sequence[Mapping[str, str]],
    source_rom: str,
    target_rom: str,
    images: tuple[bytes, bytes] | None = None,
    *,
    root: Path = repo.ROOT,
    published: Mapping[int, int] | None = None,
) -> dict[str, dict[str, int]]:
    """Validate a ledger against the stock images and the published registries."""
    if images is None:
        registered = rom_homology.load_images()
        images = (registered[source_rom].data, registered[target_rom].data)
    targets = [row["target"] for row in rows]
    if targets != sorted(set(targets)):
        raise CensusHomologyError("ledger targets must be unique and ascending")
    automatic = Counter(
        row["source"]
        for row in rows
        if row["status"] == "homolog" and row["method"] != "published-registry"
    )
    repeated = sorted(source for source, count in automatic.items() if count > 1)
    if repeated:
        raise CensusHomologyError(
            f"census methods pair one source with two targets: {', '.join(repeated)}"
        )
    by_target: dict[int, int] = {}
    for row in rows:
        _validate_ledger_row(row, images, by_target)
    resolved_published = (
        published if published is not None else published_pairs(source_rom, target_rom, root=root)
    )
    for target, source in resolved_published.items():
        if target in by_target and by_target[target] != source:
            raise CensusHomologyError(
                f"target {target:08x}: ledger source {by_target[target]:08x} "
                f"contradicts the published source {source:08x}"
            )
    return summarize(rows)


def summarize(rows: Sequence[Mapping[str, str]]) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = {}
    for kind in ("map", "axis"):
        subset = [row for row in rows if row["kind"] == kind]
        counts = Counter(row["status"] for row in subset)
        methods = Counter(row["method"] for row in subset if row["method"])
        summary[kind] = {
            "total": len(subset),
            **{status: counts.get(status, 0) for status in STATUSES},
            **{method: methods.get(method, 0) for method in METHODS},
            "bytes_equal": sum(row["bytes_equal"] == "yes" for row in subset),
        }
    return summary


def render_summary(summary: Mapping[str, Mapping[str, int]]) -> str:
    return "\n".join(
        f"{kind}: " + " ".join(f"{key}={value}" for key, value in values.items())
        for kind, values in summary.items()
    )
