"""Entity, exact-storage, and call-order operand matching for ROM correspondence."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path

from tools._rom_correspondence_models import (
    ADDRESS_RE,
    CorrespondenceError,
    EntityMatch,
    ExactStorageMatch,
    FunctionMatch,
    StorageAccessorMatch,
    pair_interp,
    read_census,
    read_interp,
    read_interp_correspondence,
)
from tools._rom_correspondence_structural import read_function_sites

SiteKey = tuple[int, str]
SiteMap = Mapping[tuple[str, str], SiteKey]
CensusCache = dict[Path, list[dict[str, str]]]
EntityEvidence = tuple[str, str, str]
OrderedEvidence = tuple[str, str, int, str]
StorageContract = tuple[str, str, str, str, int]
AccessorContract = tuple[str, str, str, str]


def _rom_address(value: str | None) -> bool:
    if value is None or ADDRESS_RE.fullmatch(value) is None:
        return False
    return 0x1000 <= int(value, 16) < 0x180000


def _entry_operands(entry: Mapping[str, str]) -> list[tuple[str, str]]:
    operands = [("Map", "df_r4")]
    if entry["family"] == "explicit":
        operands.append(("Axis", "df_r5"))
        if entry["height"]:
            operands.append(("Axis", "df_r6"))
    return operands


def _load_interp_pairs(
    source_interp: str | Path,
    target_interp: str | Path,
    interp_correspondence: str | Path | None,
) -> tuple[tuple[dict[str, str], dict[str, str]], ...]:
    correspondence_rows = (
        read_interp_correspondence(interp_correspondence)
        if interp_correspondence is not None
        else None
    )
    return pair_interp(
        read_interp(source_interp),
        read_interp(target_interp),
        correspondence_rows,
    )


def _group_wrapper_rows(
    export_dir: str | Path,
    entry: Mapping[str, str],
    cache: CensusCache,
) -> defaultdict[str, list[dict[str, str]]]:
    groups: defaultdict[str, list[dict[str, str]]] = defaultdict(list)
    for row in read_census(export_dir, entry["kernel"], cache):
        if row["wrapper"] == entry["wrapper"]:
            groups[row["accessor"]].append(row)
    return groups


def _record_site_pair_observations(
    source_groups: Mapping[str, Sequence[dict[str, str]]],
    target_groups: Mapping[str, Sequence[dict[str, str]]],
    sites: tuple[SiteMap, SiteMap],
    context: tuple[Mapping[str, FunctionMatch], Sequence[tuple[str, str]]],
    observations: defaultdict[tuple[str, str], defaultdict[str, set[EntityEvidence]]],
) -> None:
    source_sites, target_sites = sites
    function_by_source, operands = context
    for source_accessor, rows in source_groups.items():
        function_match = function_by_source.get(source_accessor)
        if function_match is None:
            continue
        by_site: defaultdict[tuple[SiteKey, str], list[dict[str, str]]] = defaultdict(list)
        for row in target_groups.get(function_match.target, ()):
            site = target_sites.get((row["accessor"], row["callsite"]))
            if site is not None:
                by_site[(site, row["branch"])].append(row)
        for source_row in rows:
            site = source_sites.get((source_row["accessor"], source_row["callsite"]))
            if site is None:
                continue
            peers_at_site = by_site.get((site, source_row["branch"]), [])
            if len(peers_at_site) != 1:
                continue
            target_row = peers_at_site[0]
            evidence: EntityEvidence = (
                source_accessor,
                source_row["callsite"],
                function_match.kind,
            )
            for entity, field in operands:
                left, right = source_row[field], target_row[field]
                if _rom_address(left) and _rom_address(right):
                    observations[(entity, left)][right].add(evidence)


def _classify_entity_matches(
    observations: Mapping[tuple[str, str], Mapping[str, Collection[tuple[object, ...]]]],
    *,
    kind_index: int,
    kind_prefix: str = "",
) -> tuple[EntityMatch, ...]:
    target_sources: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    for (entity, source), targets in observations.items():
        if len(targets) == 1:
            target_sources[(entity, next(iter(targets)))].add(source)

    result: list[EntityMatch] = []
    for (entity, source), targets in sorted(observations.items()):
        for target, evidence in sorted(targets.items()):
            if len(targets) != 1:
                status = "source-ambiguous"
            elif len(target_sources[(entity, target)]) != 1:
                status = "target-collision"
            else:
                status = "unique"
            result.append(
                EntityMatch(
                    entity=entity,
                    source=source,
                    target=target,
                    status=status,
                    sites=len(evidence),
                    function_kinds=";".join(
                        sorted({f"{kind_prefix}{item[kind_index]}" for item in evidence})
                    ),
                )
            )
    return tuple(result)


def match_entities(  # noqa: PLR0913, PLR0917
    source_export: str | Path,
    target_export: str | Path,
    source_interp: str | Path,
    target_interp: str | Path,
    function_matches: Iterable[FunctionMatch],
    interp_correspondence: str | Path | None = None,
    source_image: str | Path | None = None,
    target_image: str | Path | None = None,
) -> tuple[EntityMatch, ...]:
    """Map calibration operands at equal call ordinals in homologous functions."""
    function_by_source = {match.source: match for match in function_matches}
    observations: defaultdict[tuple[str, str], defaultdict[str, set[EntityEvidence]]] = defaultdict(
        lambda: defaultdict(set)
    )
    caches: tuple[CensusCache, CensusCache] = ({}, {})
    source_data = Path(source_image).read_bytes() if source_image is not None else None
    target_data = Path(target_image).read_bytes() if target_image is not None else None
    sites = (
        read_function_sites(source_export, image_data=source_data),
        read_function_sites(target_export, image_data=target_data),
    )
    for source_entry, target_entry in _load_interp_pairs(
        source_interp, target_interp, interp_correspondence
    ):
        source_groups = _group_wrapper_rows(source_export, source_entry, caches[0])
        target_groups = _group_wrapper_rows(target_export, target_entry, caches[1])
        _record_site_pair_observations(
            source_groups,
            target_groups,
            sites,
            (function_by_source, _entry_operands(source_entry)),
            observations,
        )
    return _classify_entity_matches(observations, kind_index=2)


def _storage_width(storage_type: str) -> int:
    if storage_type == "uint8":
        return 1
    if storage_type == "uint16":
        return 2
    raise CorrespondenceError(f"unsupported interpolation storage type {storage_type!r}")


def _operand_specs(interp: Mapping[str, str]) -> tuple[tuple[str, str, int], ...]:
    if interp["family"] != "explicit":
        return ()
    width = int(interp["width"])
    height = int(interp["height"]) if interp["height"] else 1
    specs = [
        ("Map", "df_r4", width * height * _storage_width(interp["storagetype"])),
        ("Axis", "df_r5", width * _storage_width(interp["axistype_x"])),
    ]
    if interp["height"]:
        specs.append(("Axis", "df_r6", height * _storage_width(interp["axistype_y"])))
    return tuple(specs)


def _operand_sites(
    rows: Sequence[dict[str, str]],
    wrapper: str,
    field: str,
    image_size: int,
    byte_count: int,
) -> defaultdict[int, int]:
    sites: defaultdict[int, int] = defaultdict(int)
    for row in rows:
        value = row[field]
        if row["wrapper"] != wrapper or not _rom_address(value):
            continue
        address = int(value, 16)
        if address + byte_count <= image_size:
            sites[address] += 1
    return sites


def _record_storage_pair(
    rows: tuple[Sequence[dict[str, str]], Sequence[dict[str, str]]],
    entries: tuple[Mapping[str, str], Mapping[str, str]],
    images: tuple[bytes, bytes],
    observations: defaultdict[tuple[str, int], defaultdict[int, set[StorageContract]]],
    site_counts: dict[tuple[str, int, int, StorageContract], tuple[int, int]],
) -> None:
    source_rows, target_rows = rows
    source_entry, target_entry = entries
    source_bytes, target_bytes = images
    for entity, field, byte_count in _operand_specs(source_entry):
        source_sites = _operand_sites(
            source_rows,
            source_entry["wrapper"],
            field,
            len(source_bytes),
            byte_count,
        )
        target_sites = _operand_sites(
            target_rows,
            target_entry["wrapper"],
            field,
            len(target_bytes),
            byte_count,
        )
        target_by_bytes: defaultdict[bytes, list[int]] = defaultdict(list)
        for address in target_sites:
            target_by_bytes[target_bytes[address : address + byte_count]].append(address)
        contract: StorageContract = (
            source_entry["kernel"],
            source_entry["wrapper"],
            target_entry["kernel"],
            target_entry["wrapper"],
            byte_count,
        )
        for source_address in source_sites:
            value = source_bytes[source_address : source_address + byte_count]
            for target_address in target_by_bytes[value]:
                observations[(entity, source_address)][target_address].add(contract)
                site_counts[(entity, source_address, target_address, contract)] = (
                    source_sites[source_address],
                    target_sites[target_address],
                )


def _classify_storage_matches(
    observations: Mapping[tuple[str, int], Mapping[int, set[StorageContract]]],
    site_counts: Mapping[tuple[str, int, int, StorageContract], tuple[int, int]],
) -> tuple[ExactStorageMatch, ...]:
    target_sources: defaultdict[tuple[str, int], set[int]] = defaultdict(set)
    for (entity, source_address), targets in observations.items():
        if len(targets) == 1:
            target_sources[(entity, next(iter(targets)))].add(source_address)

    result: list[ExactStorageMatch] = []
    for (entity, source_address), targets in sorted(observations.items()):
        for target_address, contracts in sorted(targets.items()):
            if len(targets) != 1:
                status = "source-ambiguous"
            elif len(target_sources[(entity, target_address)]) != 1:
                status = "target-collision"
            else:
                status = "unique"
            byte_counts = {contract[-1] for contract in contracts}
            if len(byte_counts) != 1:
                raise CorrespondenceError(
                    f"{entity} {source_address:08x}/{target_address:08x} "
                    "matches contracts with different extents"
                )
            counts = [
                site_counts[(entity, source_address, target_address, contract)]
                for contract in contracts
            ]
            result.append(
                ExactStorageMatch(
                    entity=entity,
                    source=f"{source_address:08x}",
                    target=f"{target_address:08x}",
                    status=status,
                    bytes=next(iter(byte_counts)),
                    contracts=len(contracts),
                    source_sites=sum(count[0] for count in counts),
                    target_sites=sum(count[1] for count in counts),
                )
            )
    return tuple(result)


def match_exact_storage(  # noqa: PLR0913, PLR0917
    source_export: str | Path,
    target_export: str | Path,
    source_interp: str | Path,
    target_interp: str | Path,
    source_image: str | Path,
    target_image: str | Path,
    interp_correspondence: str | Path | None = None,
) -> tuple[ExactStorageMatch, ...]:
    """Match exact operand bytes only within reviewed interpolation contracts."""
    images = (Path(source_image).read_bytes(), Path(target_image).read_bytes())
    caches: tuple[CensusCache, CensusCache] = ({}, {})
    observations: defaultdict[tuple[str, int], defaultdict[int, set[StorageContract]]] = (
        defaultdict(lambda: defaultdict(set))
    )
    site_counts: dict[tuple[str, int, int, StorageContract], tuple[int, int]] = {}
    for source_entry, target_entry in _load_interp_pairs(
        source_interp, target_interp, interp_correspondence
    ):
        source_rows = read_census(source_export, source_entry["kernel"], caches[0])
        target_rows = read_census(target_export, target_entry["kernel"], caches[1])
        _record_storage_pair(
            (source_rows, target_rows),
            (source_entry, target_entry),
            images,
            observations,
            site_counts,
        )
    return _classify_storage_matches(observations, site_counts)


def _map_accessors(rows: Sequence[dict[str, str]], wrapper: str) -> defaultdict[str, set[str]]:
    by_map: defaultdict[str, set[str]] = defaultdict(set)
    for row in rows:
        if row["wrapper"] == wrapper and _rom_address(row["df_r4"]):
            by_map[row["df_r4"]].add(row["accessor"])
    return by_map


def _classify_storage_accessors(
    observations: Mapping[str, Mapping[str, set[tuple[str, str, AccessorContract]]]],
) -> tuple[StorageAccessorMatch, ...]:
    target_sources: defaultdict[str, set[str]] = defaultdict(set)
    for source, targets in observations.items():
        if len(targets) == 1:
            target_sources[next(iter(targets))].add(source)

    result: list[StorageAccessorMatch] = []
    for source, targets in sorted(observations.items()):
        for target, evidence in sorted(targets.items()):
            if len(targets) != 1:
                status = "source-ambiguous"
            elif len(target_sources[target]) != 1:
                status = "target-collision"
            else:
                status = "unique"
            result.append(
                StorageAccessorMatch(
                    source=source,
                    target=target,
                    status=status,
                    anchors=len({(item[0], item[1]) for item in evidence}),
                    contracts=len({item[2] for item in evidence}),
                )
            )
    return tuple(result)


def match_storage_accessors(  # noqa: PLR0913, PLR0917
    source_export: str | Path,
    target_export: str | Path,
    source_interp: str | Path,
    target_interp: str | Path,
    storage_matches: Iterable[ExactStorageMatch],
    interp_correspondence: str | Path | None = None,
) -> tuple[StorageAccessorMatch, ...]:
    """Anchor accessor pairs through unique exact map-storage matches."""
    exact_maps = {
        (match.source, match.target)
        for match in storage_matches
        if match.entity == "Map" and match.status == "unique"
    }
    caches: tuple[CensusCache, CensusCache] = ({}, {})
    observations: defaultdict[str, defaultdict[str, set[tuple[str, str, AccessorContract]]]] = (
        defaultdict(lambda: defaultdict(set))
    )
    for source_entry, target_entry in _load_interp_pairs(
        source_interp, target_interp, interp_correspondence
    ):
        source_by_map = _map_accessors(
            read_census(source_export, source_entry["kernel"], caches[0]),
            source_entry["wrapper"],
        )
        target_by_map = _map_accessors(
            read_census(target_export, target_entry["kernel"], caches[1]),
            target_entry["wrapper"],
        )
        contract: AccessorContract = (
            source_entry["kernel"],
            source_entry["wrapper"],
            target_entry["kernel"],
            target_entry["wrapper"],
        )
        for source_map, target_map in exact_maps:
            source_accessors = source_by_map.get(source_map, ())
            target_accessors = target_by_map.get(target_map, ())
            if len(source_accessors) != 1 or len(target_accessors) != 1:
                continue
            source_accessor = next(iter(source_accessors))
            target_accessor = next(iter(target_accessors))
            observations[source_accessor][target_accessor].add((source_map, target_map, contract))
    return _classify_storage_accessors(observations)


def _ordered_site_groups(
    rows: Sequence[dict[str, str]],
) -> tuple[tuple[dict[str, str], ...], ...]:
    groups: defaultdict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        groups[row["callsite"]].append(row)
    return tuple(
        tuple(sorted(groups[callsite], key=lambda row: row["branch"]))
        for callsite in sorted(groups, key=lambda value: int(value, 16))
    )


def _record_ordered_pair_observations(
    source_groups: Mapping[str, Sequence[dict[str, str]]],
    target_groups: Mapping[str, Sequence[dict[str, str]]],
    source_entry: Mapping[str, str],
    function_by_source: Mapping[str, StorageAccessorMatch],
    observations: defaultdict[tuple[str, str], defaultdict[str, set[OrderedEvidence]]],
) -> None:
    operands = _entry_operands(source_entry)
    for source_accessor, source_rows in source_groups.items():
        function_match = function_by_source.get(source_accessor)
        if function_match is None:
            continue
        source_sites = _ordered_site_groups(source_rows)
        target_sites = _ordered_site_groups(target_groups.get(function_match.target, ()))
        if len(source_sites) != len(target_sites) or not source_sites:
            continue
        if any(
            len(source_site) != len(target_site)
            for source_site, target_site in zip(source_sites, target_sites, strict=True)
        ):
            continue
        for site_index, (source_site, target_site) in enumerate(
            zip(source_sites, target_sites, strict=True)
        ):
            for source_row, target_row in zip(source_site, target_site, strict=True):
                evidence: OrderedEvidence = (
                    source_accessor,
                    source_entry["wrapper"],
                    site_index,
                    function_match.kind,
                )
                for entity, field in operands:
                    left, right = source_row[field], target_row[field]
                    if _rom_address(left) and _rom_address(right):
                        observations[(entity, left)][right].add(evidence)


def match_entities_by_call_order(  # noqa: PLR0913, PLR0917
    source_export: str | Path,
    target_export: str | Path,
    source_interp: str | Path,
    target_interp: str | Path,
    accessor_matches: Iterable[StorageAccessorMatch],
    interp_correspondence: str | Path | None = None,
) -> tuple[EntityMatch, ...]:
    """Pair operands by wrapper-local call order in unique anchored functions."""
    function_by_source = {
        match.source: match for match in accessor_matches if match.status == "unique"
    }
    caches: tuple[CensusCache, CensusCache] = ({}, {})
    observations: defaultdict[tuple[str, str], defaultdict[str, set[OrderedEvidence]]] = (
        defaultdict(lambda: defaultdict(set))
    )
    for source_entry, target_entry in _load_interp_pairs(
        source_interp, target_interp, interp_correspondence
    ):
        source_groups = _group_wrapper_rows(source_export, source_entry, caches[0])
        target_groups = _group_wrapper_rows(target_export, target_entry, caches[1])
        _record_ordered_pair_observations(
            source_groups,
            target_groups,
            source_entry,
            function_by_source,
            observations,
        )
    return _classify_entity_matches(observations, kind_index=3, kind_prefix="ordered-")
