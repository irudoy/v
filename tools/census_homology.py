"""Pair the accessor census of two ROMs at table level.

The entities are the ROM operands of registered interpolation entries: the map
in `df_r4` and the axis arrays in `df_r5` and `df_r6`. A target entity receives
a source homolog through three independent methods, applied in this order:

1. `aligned-reference`: a source function and its best target function are
   aligned by instruction shape, and the two entities are the literal values of
   aligned instructions. Every vote of the source entity names one target.
2. `unique-exact-content`: the stored bytes and geometry of an unpaired target
   entity occur once in each census, and the source entity has no pair.
3. `published-registry`: the reviewed definition correspondences and the
   target-native table registry publish both entities under one role. A
   published pair may name a source that a census method pairs with another
   target: the target image stores separate copies of one source table for
   separate readers. A published pair may also cross a storage change: the
   two entities then differ in geometry.

A pair records the geometry of both entities. Its bytes are equal when both
entities have one geometry and store the same bytes over that extent.

The inputs are the L0 exports of the layouts of the two ROMs. `--check`
validates the tracked ledger against the registered stock images and the
published registries and requires it to equal the ledger that L0 produces.
"""

from __future__ import annotations

import argparse
import csv
import sys
import tomllib
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kb.census import (  # noqa: E402
    ELEMENT_BYTES,
    LEDGER_FIELDS,
    METHODS,
    STATUSES,
    UNPAIRED_NOTES,
    CensusHomologyError,
    _map_geometry,  # noqa: F401
    entities_equal,
    geometry_bytes,
    read_entities,
    read_ledger,
    render_ledger,
    render_summary,
    summarize,
    write_ledger,
)
from romcore import rom_homology  # noqa: E402

from kb import census as kb_census  # noqa: E402
from kb import l0_store  # noqa: E402
from tools import rom_correspondence, rom_sources  # noqa: E402

MIN_FUNCTION_RATIO = 0.75
MIN_TOKEN_OVERLAP = 0.55
CANDIDATE_LIMIT = 12
NATIVE_REGISTRY = ROOT / "defs" / "registries" / "vq37-native-tables.toml"
DEFINITION_ADDRESSES = {
    "1EK7A": ROOT / "defs" / "registries" / "JK08A-1EK7A.definition-addresses.csv",
    "1ND0A": ROOT / "defs" / "registries" / "JK08A-1ND.definition-addresses.csv",
    "1ND3B": ROOT / "defs" / "registries" / "JK08A-1ND.definition-addresses.csv",
    "1ME3B": ROOT / "defs" / "registries" / "JK08A-1ME3B.definition-addresses.csv",
    "JK78C": ROOT / "defs" / "registries" / "JK08A-JK78C.definition-addresses.csv",
}

__all__ = [
    "CANDIDATE_LIMIT",
    "DEFINITION_ADDRESSES",
    "ELEMENT_BYTES",
    "LEDGER_FIELDS",
    "METHODS",
    "MIN_FUNCTION_RATIO",
    "MIN_TOKEN_OVERLAP",
    "NATIVE_REGISTRY",
    "STATUSES",
    "UNPAIRED_NOTES",
    "CensusHomologyError",
    "aligned_ordinals",
    "best_function",
    "build_ledger",
    "entities_equal",
    "geometry_bytes",
    "ledger_path",
    "main",
    "published_pairs",
    "read_entities",
    "read_ledger",
    "read_tokens",
    "reference_votes",
    "render_ledger",
    "render_summary",
    "summarize",
    "validate_ledger",
    "write_ledger",
]


def ledger_path(source_rom: str, target_rom: str) -> Path:
    return ROOT / "defs" / "registries" / f"{source_rom}-{target_rom}.census-correspondence.csv"


def _shown(path: str | Path) -> Path:
    path = Path(path).resolve()
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def read_tokens(
    export_dir: str | Path,
    image_data: bytes | None = None,
) -> dict[str, tuple[str, ...]]:
    """Return {function: instruction shapes in ordinal order}."""
    try:
        return l0_store.read_shape_tokens(export_dir, image_data=image_data)
    except l0_store.L0StoreError as error:
        raise CensusHomologyError(str(error)) from error


def best_function(  # noqa: PLR0913, PLR0917
    source: str,
    source_tokens: Mapping[str, Sequence[str]],
    target_tokens: Mapping[str, Sequence[str]],
    exact: Mapping[str, str],
    reserved: set[str],
    target_counts: Mapping[str, Counter[str]] | None = None,
) -> tuple[float, str] | None:
    """Return (ratio, target) of the best shape alignment, or None."""
    if source in exact:
        return 1.0, exact[source]
    shapes = source_tokens[source]
    counts = Counter(shapes)
    candidates: list[tuple[float, str]] = []
    for target in sorted(target_tokens):
        other = target_tokens[target]
        if target in reserved or not 0.6 * len(shapes) <= len(other) <= 1.6 * len(shapes):
            continue
        other_counts = target_counts[target] if target_counts is not None else Counter(other)
        overlap = sum((counts & other_counts).values()) / max(len(shapes), len(other))
        if overlap > MIN_TOKEN_OVERLAP:
            candidates.append((-overlap, target))
    scored = [
        (-SequenceMatcher(None, shapes, target_tokens[target], autojunk=False).ratio(), target)
        for _overlap, target in sorted(candidates)[:CANDIDATE_LIMIT]
    ]
    if not scored:
        return None
    ratio, target = min(scored)
    return -ratio, target


def aligned_ordinals(
    source_shapes: Sequence[str],
    target_shapes: Sequence[str],
) -> dict[int, int]:
    matcher = SequenceMatcher(None, source_shapes, target_shapes, autojunk=False)
    return {
        left + offset: right + offset
        for left, right, size in matcher.get_matching_blocks()
        for offset in range(size)
    }


def _entity_loads(
    export: str | Path,
    entities: Mapping[int, tuple[str, str]],
    image_data: bytes | None,
) -> defaultdict[str, defaultdict[int, list[int]]]:
    loads: defaultdict[str, defaultdict[int, list[int]]] = defaultdict(lambda: defaultdict(list))
    for row in rom_correspondence.read_function_references(export, image_data=image_data):
        if row.width == 4 and int(row.value_hex, 16) in entities:
            loads[row.func_addr][row.ordinal].append(int(row.value_hex, 16))
    return loads


def reference_votes(
    source_export: str | Path,
    target_export: str | Path,
    source_entities: Mapping[int, tuple[str, str]],
    target_entities: Mapping[int, tuple[str, str]],
    images: tuple[bytes, bytes] | None = None,
) -> defaultdict[int, Counter[int]]:
    """Vote target entities for source entities through aligned literal loads."""
    source_sigs = rom_correspondence.read_signatures(
        Path(source_export) / "function_signatures.csv"
    )
    target_sigs = rom_correspondence.read_signatures(
        Path(target_export) / "function_signatures.csv"
    )
    exact = {
        match.source: match.target
        for match in rom_correspondence.match_functions(source_sigs, target_sigs)
    }
    reserved = set(exact.values())
    source_image, target_image = images if images is not None else (None, None)
    source_tokens = read_tokens(source_export, image_data=source_image)
    target_tokens = read_tokens(target_export, image_data=target_image)
    target_counts = {function: Counter(shapes) for function, shapes in target_tokens.items()}

    source_loads = _entity_loads(source_export, source_entities, source_image)
    target_loads = _entity_loads(target_export, target_entities, target_image)
    votes: defaultdict[int, Counter[int]] = defaultdict(Counter)
    for function in sorted(source_loads):
        if function not in source_tokens:
            continue
        best = best_function(function, source_tokens, target_tokens, exact, reserved, target_counts)
        if best is None or best[0] < MIN_FUNCTION_RATIO:
            continue
        target = best[1]
        ordinals = aligned_ordinals(source_tokens[function], target_tokens[target])
        for ordinal, values in source_loads[function].items():
            peer = ordinals.get(ordinal)
            if peer is None:
                continue
            for value in values:
                for other in target_loads.get(target, {}).get(peer, ()):
                    votes[value][other] += 1
    return votes


def _definition_targets(rom: str) -> dict[tuple[str, str, str], int]:
    path = DEFINITION_ADDRESSES.get(rom)
    if path is None or not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as source:
        return {
            (str(row["entity"]), str(row["source"]), str(row["variant"])): int(
                str(row["target"]), 16
            )
            for row in csv.DictReader(source)
            if row["target"]
        }


def published_pairs(source_rom: str, target_rom: str) -> dict[int, int]:
    """Return {target address: source address} of roles published for both ROMs."""
    pairs: dict[int, int] = {}
    left_defs, right_defs = _definition_targets(source_rom), _definition_targets(target_rom)
    for key in sorted(left_defs.keys() & right_defs.keys()):
        pairs[right_defs[key]] = left_defs[key]
    with NATIVE_REGISTRY.open("rb") as source:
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


def _content_index(
    entities: Mapping[int, tuple[str, str]],
    image: bytes,
) -> defaultdict[tuple[str, str, bytes], list[int]]:
    index: defaultdict[tuple[str, str, bytes], list[int]] = defaultdict(list)
    for address, (kind, geometry) in entities.items():
        index[(kind, geometry, _stored(image, address, geometry))].append(address)
    return index


def _pair_by_votes(
    source_entities: Mapping[int, tuple[str, str]],
    target_entities: Mapping[int, tuple[str, str]],
    votes: Mapping[int, Mapping[int, int]],
) -> tuple[dict[int, tuple[int, str]], dict[int, list[int]]]:
    claims: defaultdict[int, list[tuple[int, bool]]] = defaultdict(list)
    for source, counter in votes.items():
        for target in counter:
            claims[target].append((source, len(counter) == 1))

    paired: dict[int, tuple[int, str]] = {}
    ambiguous: dict[int, list[int]] = {}
    for target, items in claims.items():
        clean = sorted(source for source, single in items if single)
        if len(clean) == 1 and source_entities[clean[0]] == target_entities[target]:
            paired[target] = (clean[0], "aligned-reference")
        else:
            ambiguous[target] = sorted(source for source, _single in items)
    return paired, ambiguous


def _pair_by_exact_content(
    entities: tuple[Mapping[int, tuple[str, str]], Mapping[int, tuple[str, str]]],
    images: tuple[bytes, bytes],
    published: Mapping[int, int],
    paired: dict[int, tuple[int, str]],
    ambiguous: Mapping[int, list[int]],
) -> dict[int, str]:
    source_entities, target_entities = entities
    source_image, target_image = images
    source_content = _content_index(source_entities, source_image)
    target_content = _content_index(target_entities, target_image)
    notes: dict[int, str] = {}
    for target in sorted(target_entities):
        if target in paired or target in ambiguous:
            continue
        kind, geometry = target_entities[target]
        key = (kind, geometry, _stored(target_image, target, geometry))
        taken = {source for source, _method in paired.values()}
        candidates = [item for item in source_content.get(key, ()) if item not in taken]
        if len(set(key[2])) <= 1:
            notes[target] = "flat-content"
        elif len(candidates) == 1 and len(target_content[key]) == 1:
            reviewed = published.get(target)
            if reviewed not in source_entities or reviewed == candidates[0]:
                paired[target] = (candidates[0], "unique-exact-content")
        elif candidates:
            notes[target] = "duplicate-content"
        else:
            notes[target] = "no-content-match"
    return notes


def _apply_published_pairs(
    entities: tuple[Mapping[int, tuple[str, str]], Mapping[int, tuple[str, str]]],
    published: Mapping[int, int],
    paired: dict[int, tuple[int, str]],
    ambiguous: dict[int, list[int]],
    notes: dict[int, str],
) -> None:
    source_entities, target_entities = entities
    for target, source in sorted(published.items()):
        if target not in target_entities or source not in source_entities:
            continue
        if target in paired:
            if paired[target][0] != source:
                raise CensusHomologyError(
                    f"{target:08x}: census pair {paired[target][0]:08x} contradicts "
                    f"the published pair {source:08x}"
                )
            continue
        paired[target] = (source, "published-registry")
        ambiguous.pop(target, None)
        notes.pop(target, None)


def build_ledger(
    source_entities: Mapping[int, tuple[str, str]],
    target_entities: Mapping[int, tuple[str, str]],
    votes: Mapping[int, Mapping[int, int]],
    published: Mapping[int, int],
    images: tuple[bytes, bytes],
) -> list[dict[str, str]]:
    """Classify every target entity and return ledger rows."""
    paired, ambiguous = _pair_by_votes(source_entities, target_entities, votes)
    notes = _pair_by_exact_content(
        (source_entities, target_entities), images, published, paired, ambiguous
    )
    _apply_published_pairs((source_entities, target_entities), published, paired, ambiguous, notes)

    rows: list[dict[str, str]] = []
    for target in sorted(target_entities):
        kind, geometry = target_entities[target]
        row = dict.fromkeys(LEDGER_FIELDS, "")
        row.update(kind=kind, target=f"{target:08x}", geometry=geometry)
        if target in paired:
            source, method = paired[target]
            source_geometry = source_entities[source][1]
            equal = entities_equal(images, source, source_geometry, target, geometry)
            row.update(
                status="homolog",
                source=f"{source:08x}",
                source_geometry=source_geometry,
                method=method,
                bytes_equal="yes" if equal else "no",
            )
        elif target in ambiguous:
            row.update(
                status="ambiguous",
                note=" ".join(f"{item:08x}" for item in ambiguous[target]),
            )
        else:
            row.update(status="unpaired", note=notes[target])
        rows.append(row)
    return rows


def validate_ledger(
    rows: Sequence[Mapping[str, str]],
    source_rom: str,
    target_rom: str,
    images: tuple[bytes, bytes] | None = None,
) -> dict[str, dict[str, int]]:
    """Validate a ledger against the stock images and the published registries."""
    return kb_census.validate_ledger(
        rows,
        source_rom,
        target_rom,
        images,
        published=published_pairs(source_rom, target_rom),
    )


def _run_cli(args: argparse.Namespace) -> int:
    path = args.output or ledger_path(args.source, args.target)
    source_export = args.source_export or rom_sources.l0_dir(args.source)
    target_export = args.target_export or rom_sources.l0_dir(args.target)
    registered = rom_homology.load_images()
    images = (registered[args.source].data, registered[args.target].data)
    source_entities = read_entities(
        ROOT / "defs" / "registries" / f"{args.source}.interp.csv",
        source_export,
        len(images[0]),
    )
    target_interp = args.target_interp or ROOT / "defs" / "registries" / f"{args.target}.interp.csv"
    target_entities = read_entities(target_interp, target_export, len(images[1]))
    votes = reference_votes(
        source_export, target_export, source_entities, target_entities, images=images
    )
    rows = build_ledger(
        source_entities,
        target_entities,
        votes,
        published_pairs(args.source, args.target),
        images,
    )
    if args.check:
        summary = validate_ledger(read_ledger(path), args.source, args.target, images)
        if path.read_bytes() != render_ledger(rows).encode("utf-8"):
            raise CensusHomologyError(
                f"{_shown(path)} differs from the ledger that "
                f"{_shown(source_export)} and {_shown(target_export)} produce; "
                "regenerate it"
            )
        print(render_summary(summary))
        print(f"status=PASS ledger={_shown(path)}")
        return 0
    write_ledger(path, rows)
    print(render_summary(validate_ledger(rows, args.source, args.target, images)))
    print(f"source_entities={len(source_entities)} output={path}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    description = (__doc__ or "").splitlines()[0]
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--source", default="1ND0A")
    parser.add_argument("--target", default="1ME3B")
    parser.add_argument(
        "--source-export", type=Path, help="default: the L0 of the source ROM's layout"
    )
    parser.add_argument(
        "--target-export", type=Path, help="default: the L0 of the target ROM's layout"
    )
    parser.add_argument(
        "--target-interp", type=Path, help="draft interpolation registry for an unpublished layout"
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        return _run_cli(args)
    except (
        CensusHomologyError,
        rom_correspondence.CorrespondenceError,
        rom_homology.HomologyError,
        rom_sources.SourceModelError,
    ) as error:
        print(f"census_homology: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
