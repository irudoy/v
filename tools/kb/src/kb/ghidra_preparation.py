"""Reviewed, exact-image preparation shared by export and on-demand code.

Plans bind registered seed entries, current ROM bytes, fragment joins, and the
primary scripts. Preparation never saves a program or recovers outside regions.
A sealed receipt binds the outputs of one independently prepared session.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from kb import repo
from kb._ghidra_preparation_io import (  # noqa: F401
    CATALOG_INPUT,
    CONFIG_INPUT,
    HOMOLOGY_INPUT,
    MERGES,
    SNAPSHOT_SUFFIXES,
    VIRTUAL_SOURCES,
    _expected_snapshots,
    _wire_text,
    check_exports,
    session,
    verify_receipt,
    verify_stage,
    verify_wire,
    write_plan,
)
from kb._ghidra_preparation_io import (
    config_bytes as _config_bytes,
)
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

SEEDS = Path("tools/ghidra/seeds")
SCRIPTS = ("PrepareProgram.java", "RecoverFuncs.java", "AnalyzeFuncs.java", "MergeFuncs.java")
OUTPUT_SCRIPTS = (
    "ProgramSha256.java",
    "ExportGraph.java",
    "ExportXrefs.java",
    "ExportFunctionSignatures.java",
    "ResolveAccessors.java",
    "DecompileFuncs.java",
    "DumpFuncListing.java",
)
BUILDERS = (
    "tools/kb/src/kb/ghidra_preparation.py",
    "tools/kb/src/kb/_ghidra_preparation_io.py",
    "tools/ghidra/preparation.py",
    "tools/ghidra/decompile.py",
    "tools/ghidra/decompile.sh",
    "tools/ghidra/program_name.py",
    "tools/ghidra/export-l0.sh",
    "tools/kb/src/kb/l0.py",
    "tools/kb/src/kb/_l0_core.py",
    "tools/kb/src/kb/_l0_check.py",
    "tools/kb/src/kb/l0_store.py",
    "tools/kb/src/kb/_l0_store_ranges.py",
    "tools/kb/src/kb/_l0_store_refs.py",
    "tools/kb/src/kb/sh2.py",
    "tools/kb/src/kb/_sh2_disasm.py",
)
ADDRESS = re.compile(r"[0-9a-f]{8}")
DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Fragment:
    entry: int
    instructions: int
    instruction_sha256: str


@dataclass(frozen=True)
class Seed:
    entry: int
    sites: tuple[int, ...]
    bytes: int
    instructions: int
    ranges: int
    instruction_sha256: str
    fragments: tuple[Fragment, ...]


@dataclass(frozen=True)
class Dispatch:
    entry: int
    site: int
    table: int
    targets: tuple[int, ...]
    former_entry: int
    former_end: int
    former_instruction_sha256: str
    ranges: tuple[tuple[int, int], ...]
    instruction_sha256: str

    @property
    def table_end(self) -> int:
        return self.table + 4 * len(self.targets)

    @property
    def bytes(self) -> int:
        return sum(end - start for start, end in self.ranges)

    @property
    def sites(self) -> frozenset[int]:
        return frozenset(site for start, end in self.ranges for site in range(start, end, 2))


@dataclass(frozen=True)
class DataTable:
    start: int
    end: int
    element: str
    sha256: str
    former_entry: int
    former_end: int
    former_instruction_sha256: str


@dataclass(frozen=True)
class Plan:
    layout: str
    image: str
    image_sha256: str
    image_size: int
    seeds: tuple[Seed, ...]
    pins: tuple[tuple[int, bytes], ...]
    references: tuple[tuple[int, int, int, str], ...]
    joins: tuple[tuple[int, int], ...]
    forbidden_entries: tuple[int, ...]
    inputs: dict[str, str]
    dispatches: tuple[Dispatch, ...] = ()
    data_tables: tuple[DataTable, ...] = ()
    # {input path: file}: the inputs whose bytes a session reads from another
    # file than the tracked one, as the registry that a proposed change renders.
    sources: dict[str, Path] = field(default_factory=dict)
    snapshots: dict[str, bytes] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.inputs, sort_keys=True).encode()).hexdigest()

    @property
    def manifest(self) -> dict[str, object]:
        return {"schema_version": 1, "inputs": self.inputs}


def _keys(row: object, wanted: Sequence[str], where: str) -> None:
    if not isinstance(row, dict) or set(row) != set(wanted):
        raise KbError(f"{where}: keys must be {', '.join(wanted)}")


def _address(value: object, where: str) -> int:
    if not isinstance(value, str) or ADDRESS.fullmatch(value) is None:
        raise KbError(f"{where}: expected eight lowercase hexadecimal digits")
    return int(value, 16)


def _digest(value: object, where: str) -> str:
    if not isinstance(value, str) or DIGEST.fullmatch(value) is None:
        raise KbError(f"{where}: expected a SHA-256 digest")
    return value


def _positive(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise KbError(f"{where}: expected a positive integer")
    return value


def _tables(value: object, where: str) -> list[dict[str, object]]:
    if not isinstance(value, list) or not value:
        raise KbError(f"{where}: expected a nonempty array of tables")
    tables: list[dict[str, object]] = []
    for row in value:
        if not isinstance(row, dict):
            raise KbError(f"{where}: expected a nonempty array of tables")
        tables.append({str(k): v for k, v in row.items()})
    return tables


def _addresses(values: object, where: str) -> tuple[int, ...]:
    if not isinstance(values, list):
        raise KbError(f"{where}: expected an address array")
    result = tuple(_address(value, where) for value in values)
    if len(set(result)) != len(result):
        raise KbError(f"{where}: duplicate address")
    return result


def _joins(layout: str, root: Path) -> tuple[tuple[int, int], ...]:
    path = root / MERGES / f"{layout}.csv"
    if not path.is_file():
        raise KbError(f"{path}: a seed preparation requires a merge registry")
    lines = [line for line in path.read_text().splitlines() if line and not line.startswith("#")]
    reader = csv.reader(lines)
    if next(reader, None) != ["entry", "fragment", "note"]:
        raise KbError(f"{path}: expected entry,fragment,note")
    pairs: list[tuple[int, int]] = []
    seen: set[int] = set()
    for row in reader:
        if len(row) != 3 or not row[2].strip():
            raise KbError(f"{path}: expected reviewed entry,fragment,note")
        entry, fragment = (_address(value, str(path)) for value in row[:2])
        if entry == fragment or fragment in seen:
            raise KbError(f"{path}: a fragment joins one other entry")
        seen.add(fragment)
        pairs.append((entry, fragment))
    return tuple(pairs)


def _parse_dispatch_ranges(
    raw_ranges: object,
    table: int,
    table_end: int,
    data_len: int,
    where: str,
) -> list[tuple[int, int]]:
    if not isinstance(raw_ranges, list) or not raw_ranges:
        raise KbError(f"{where}: dispatch requires explicit code ranges")
    ranges: list[tuple[int, int]] = []
    for span in raw_ranges:
        if not isinstance(span, list) or len(span) != 2:
            raise KbError(f"{where}: dispatch range requires start and exclusive end")
        start, end = (_address(value, where) for value in span)
        if (
            start & 1
            or end & 1
            or not start < end <= data_len
            or (start < table_end and table < end)
            or (ranges and start <= ranges[-1][1])
        ):
            raise KbError(f"{where}: dispatch code ranges overlap data or each other")
        ranges.append((start, end))
    return ranges


def _parse_dispatch_row(row: Mapping[str, object], data: bytes, where: str) -> Dispatch:
    _keys(
        row,
        (
            "entry",
            "site",
            "table",
            "targets",
            "former_entry",
            "former_end",
            "former_instruction_sha256",
            "ranges",
            "instruction_sha256",
        ),
        where,
    )
    entry, site, table, former, former_end = (
        _address(row[key], where)
        for key in ("entry", "site", "table", "former_entry", "former_end")
    )
    targets = _addresses(row["targets"], where)
    table_end = table + 4 * len(targets)
    if (
        not targets
        or len(targets) > 256
        or table & 3
        or former != table
        or not table_end < former_end <= len(data)
        or former_end & 1
    ):
        raise KbError(f"{where}: invalid dispatch table or former body")
    former_sha = _digest(row["former_instruction_sha256"], where)
    if hashlib.sha256(data[former:former_end]).hexdigest() != former_sha:
        raise KbError(f"{where}: former dispatch body differs from the exact image")
    ranges = _parse_dispatch_ranges(row["ranges"], table, table_end, len(data), where)
    code = {at for start, end in ranges for at in range(start, end, 2)}
    if entry != ranges[0][0] or site not in code or any(target not in code for target in targets):
        raise KbError(f"{where}: dispatch entry, site and targets must lie in its code")
    if int.from_bytes(data[site : site + 2], "big") & 0xF0FF != 0x402B:
        raise KbError(f"{where}: dispatch requires an SH-2 register jump")
    actual = tuple(int.from_bytes(data[at : at + 4], "big") for at in range(table, table_end, 4))
    if actual != targets:
        raise KbError(f"{where}: dispatch targets differ from the exact image")
    instruction_sha = _digest(row["instruction_sha256"], where)
    if (
        hashlib.sha256(b"".join(data[start:end] for start, end in ranges)).hexdigest()
        != instruction_sha
    ):
        raise KbError(f"{where}: dispatch code differs from the exact image")
    return Dispatch(
        entry,
        site,
        table,
        targets,
        former,
        former_end,
        former_sha,
        tuple(ranges),
        instruction_sha,
    )


def _dispatches(rows: object, data: bytes, where: str) -> tuple[Dispatch, ...]:
    result = [_parse_dispatch_row(row, data, where) for row in _tables(rows, where)]
    if len({item.entry for item in result}) != len(result):
        raise KbError(f"{where}: duplicate dispatch owner")
    for index, item in enumerate(result):
        for other in result[:index]:
            if (
                item.sites & other.sites
                or (item.table < other.table_end and other.table < item.table_end)
                or any(item.table <= site < item.table_end for site in other.sites)
                or any(other.table <= site < other.table_end for site in item.sites)
            ):
                raise KbError(f"{where}: dispatch contracts overlap")
    return tuple(result)


def _data_tables(rows: object, data: bytes, where: str) -> tuple[DataTable, ...]:
    result: list[DataTable] = []
    for row in _tables(rows, where):
        _keys(
            row,
            (
                "start",
                "end",
                "element",
                "sha256",
                "former_entry",
                "former_end",
                "former_instruction_sha256",
            ),
            where,
        )
        start, end, former, former_end = (
            _address(row[key], where) for key in ("start", "end", "former_entry", "former_end")
        )
        element = row["element"]
        if (
            not isinstance(element, str)
            or element != "s16"
            or any(at & 1 for at in (start, end, former, former_end))
            or not start <= former < former_end <= end <= len(data)
        ):
            raise KbError(f"{where}: invalid signed-16 data table or former body")
        digest = _digest(row["sha256"], where)
        former_digest = _digest(row["former_instruction_sha256"], where)
        if hashlib.sha256(data[start:end]).hexdigest() != digest:
            raise KbError(f"{where}: data table differs from the exact image")
        if hashlib.sha256(data[former:former_end]).hexdigest() != former_digest:
            raise KbError(f"{where}: former data-table body differs from the exact image")
        item = DataTable(start, end, element, digest, former, former_end, former_digest)
        if any(start < other.end and other.start < end for other in result):
            raise KbError(f"{where}: data tables overlap")
        result.append(item)
    return tuple(result)


def _catalog_bytes(layout: repo.Layout, root: Path) -> bytes:
    """Canonical catalog record of the layout's L0 image; other rows are not inputs."""
    image = repo.images(root)[layout.image]
    payload = {
        "rom": image.rom,
        "path": image.path.relative_to(root / "rom-images").as_posix(),
        "sha256": image.sha256,
        "stage": image.stage,
    }
    return (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _homology_bytes(layout: repo.Layout) -> bytes:
    """Canonical family binding of the layout's L0 image; other families are omitted."""
    payload = {
        "id": layout.id,
        "family": layout.family,
        "kind": layout.kind,
        "mcu": layout.mcu,
        "image": layout.image,
    }
    return (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()


def execution_inputs(layout_id: str, root: Path | str = repo.ROOT) -> tuple[Path, ...]:
    """Actual output producers and the selected layout census inputs.

    These hashes prevent a kept output from receiving the current manifest
    after its producer or census contract changes. The executed producers
    remain bound even when the configured script list omits one of them.
    """
    root_path = Path(root)
    settings = repo.config(root_path).get("l0")
    if not isinstance(settings, dict):
        raise KbError(f"{repo.CONFIG}: the output preparation requires [l0]")
    scripts = settings.get("scripts")
    if (
        not isinstance(scripts, list)
        or not scripts
        or any(
            not isinstance(name, str) or Path(name).name != name or not name.endswith(".java")
            for name in scripts
        )
    ):
        raise KbError(f"{repo.CONFIG}: l0.scripts must contain local Java script names")
    census = settings.get("census", {}).get(layout_id)
    if not isinstance(census, dict) or not isinstance(census.get("interp"), str):
        raise KbError(f"{repo.CONFIG}: [l0.census.{layout_id}].interp is missing")
    interp = Path(census["interp"])
    if interp.is_absolute() or ".." in interp.parts or not interp.parts:
        raise KbError(f"{repo.CONFIG}: the census registry must be a repository path")
    found = {interp}
    found.update(repo.GHIDRA_SCRIPTS / name for name in set(scripts) | set(OUTPUT_SCRIPTS))
    for path in found:
        if not (root_path / path).is_file():
            raise KbError(f"{path}: a primary output preparation input is missing")
    return tuple(sorted(found))


def _parse_pins(rows: object, data: bytes, where: str) -> tuple[tuple[int, bytes], ...]:
    pins: list[tuple[int, bytes]] = []
    for row in _tables(rows, where):
        _keys(row, ("address", "bytes"), where)
        address = _address(row["address"], where)
        raw_value = row["bytes"]
        if not isinstance(raw_value, str) or re.fullmatch(r"(?:[0-9a-f]{2})+", raw_value) is None:
            raise KbError(f"{where}: pin bytes must be nonempty lowercase hexadecimal")
        value = bytes.fromhex(raw_value)
        if data[address : address + len(value)] != value:
            raise KbError(f"{where}: pin {address:08x} differs from the exact image")
        pins.append((address, value))
    if len({address for address, _ in pins}) != len(pins):
        raise KbError(f"{where}: duplicate pin")
    return tuple(pins)


def _parse_seeds(
    rows: object,
    pins: tuple[tuple[int, bytes], ...],
    size: int,
    where: str,
) -> tuple[Seed, ...]:
    seeds: list[Seed] = []
    for row in _tables(rows, where):
        wanted: tuple[str, ...] = (
            "entry",
            "sites",
            "bytes",
            "instructions",
            "ranges",
            "instruction_sha256",
            *(("fragment",) if "fragment" in row else ()),
        )
        _keys(row, wanted, where)
        entry = _address(row["entry"], where)
        sites = _addresses(row["sites"], where)
        if (
            not sites
            or entry & 1
            or entry >= size
            or any(site & 1 or site >= size for site in sites)
        ):
            raise KbError(f"{where}: seed and sites must identify aligned instructions")
        if not any(address == entry and len(value) >= 2 for address, value in pins):
            raise KbError(f"{where}: seed {entry:08x} lacks an exact prologue pin")
        fragments: list[Fragment] = []
        for fragment in _tables(row["fragment"], where) if "fragment" in row else ():
            _keys(fragment, ("entry", "instructions", "instruction_sha256"), where)
            fragments.append(
                Fragment(
                    _address(fragment["entry"], where),
                    _positive(fragment["instructions"], where),
                    _digest(fragment["instruction_sha256"], where),
                )
            )
        if len({f.entry for f in fragments}) != len(fragments):
            raise KbError(f"{where}: seed requires unique reviewed fragments")
        seeds.append(
            Seed(
                entry,
                sites,
                _positive(row["bytes"], where),
                _positive(row["instructions"], where),
                _positive(row["ranges"], where),
                _digest(row["instruction_sha256"], where),
                tuple(fragments),
            )
        )
    if not seeds or len({s.entry for s in seeds}) != len(seeds):
        raise KbError(f"{where}: preparation requires unique reviewed seeds")
    return tuple(seeds)


def _parse_references(
    rows: object,
    seeds: tuple[Seed, ...],
    pins: tuple[tuple[int, bytes], ...],
    where: str,
) -> tuple[tuple[int, int, int, str], ...]:
    references: list[tuple[int, int, int, str]] = []
    for row in _tables(rows, where):
        _keys(row, ("owner", "site", "target", "type"), where)
        ref_type = row["type"]
        if not isinstance(ref_type, str) or ref_type not in ("read", "write", "call"):
            raise KbError(f"{where}: reference type must be read, write, or call")
        owner, site, target = (_address(row[key], where) for key in ("owner", "site", "target"))
        seed = next((s for s in seeds if s.entry == owner), None)
        if seed is None or site not in seed.sites:
            raise KbError(f"{where}: reference has no reviewed seed/site owner")
        references.append((owner, site, target, ref_type))
    if len(set(references)) != len(references):
        raise KbError(f"{where}: duplicate reviewed reference")
    # A seed entry is reached through a pinned pointer word, or through a
    # reviewed call of another seed: the function that the analysis of that
    # seed creates at its call target.
    for seed in seeds:
        if not (
            any(value == seed.entry.to_bytes(4, "big") for _, value in pins)
            or any(
                target == seed.entry and type_ == "call" and owner != seed.entry
                for owner, _, target, type_ in references
            )
        ):
            raise KbError(
                f"{where}: seed {seed.entry:08x} lacks an exact entry-pointer pin "
                "and a reviewed call of another seed"
            )
    return tuple(references)


def _validate_seed_joins(
    seeds: tuple[Seed, ...],
    joins: tuple[tuple[int, int], ...],
    forbidden: tuple[int, ...],
    where: str,
) -> set[int]:
    for seed in seeds:
        for fragment in seed.fragments:
            if (seed.entry, fragment.entry) not in joins:
                raise KbError(f"{where}: fragment {fragment.entry:08x} lacks a reviewed join")
    seed_entries = {seed.entry for seed in seeds}
    fragment_entries = [fragment.entry for seed in seeds for fragment in seed.fragments]
    if (
        len(set(fragment_entries)) != len(fragment_entries)
        or seed_entries & set(fragment_entries)
        or any(seed.bytes != seed.instructions * 2 for seed in seeds)
    ):
        raise KbError(f"{where}: conflicting seed/fragment entries or instruction size")
    if set(forbidden) & seed_entries:
        raise KbError(f"{where}: a seed is forbidden")
    return seed_entries | set(fragment_entries) | set(forbidden)


def _validate_contract_conflicts(
    reserved: set[int],
    known_code: set[int],
    dispatches: tuple[Dispatch, ...],
    data_tables: tuple[DataTable, ...],
    where: str,
) -> None:
    if any(item.entry in reserved or item.former_entry in reserved for item in dispatches):
        raise KbError(f"{where}: dispatch conflicts with a seed, join or forbidden entry")
    for item in data_tables:
        if any(item.start <= site < item.end for site in known_code) or any(
            any(item.start <= site < item.end for site in dispatch.sites)
            or (item.start < dispatch.table_end and dispatch.table < item.end)
            for dispatch in dispatches
        ):
            raise KbError(f"{where}: data table conflicts with another preparation contract")


def plan(
    layout_id: str,
    root: Path | str = repo.ROOT,
    registry: Path | str | None = None,
    *,
    layout: repo.Layout | None = None,
) -> Plan | None:
    """The reviewed primary preparation, or None for an unconfigured layout.

    This read-only API performs no graph access, enrollment, or Ghidra call.
    Seed.fragments identify the reviewed former entries for owner integration.
    `registry` is a file whose bytes take the place of the census registry of
    the layout: the registry that a proposed change renders, which the plan
    binds as that input once the change writes the same bytes.
    """
    root_path = Path(root)
    resolved_layout = layout or repo.layout(layout_id, root_path)
    path = root_path / SEEDS / f"{layout_id}.toml"
    if not path.is_file():
        return None
    try:
        document = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise KbError(f"{path}: {error}") from error
    where = str(path)
    _keys(
        document,
        (
            "schema_version",
            "layout",
            "image",
            "image_sha256",
            "image_size",
            "forbidden_entries",
            "seed",
            "pin",
            "reference",
            *(key for key in ("dispatch", "data_table") if key in document),
        ),
        where,
    )
    if document["schema_version"] != 1 or isinstance(document["schema_version"], bool):
        raise KbError(f"{path}: unsupported preparation schema")
    if (document["layout"], document["image"]) != (resolved_layout.id, resolved_layout.image):
        raise KbError(f"{path}: preparation names another layout or image")
    image = repo.images(root_path)[resolved_layout.image]
    expected_sha = _digest(document["image_sha256"], where)
    data = image.path.read_bytes()
    size = _positive(document["image_size"], where)
    if (
        expected_sha != image.sha256
        or hashlib.sha256(data).hexdigest() != expected_sha
        or len(data) != size
    ):
        raise KbError(f"{path}: preparation differs from the registered image bytes")
    pins = _parse_pins(document["pin"], data, where)
    seeds = _parse_seeds(document["seed"], pins, size, where)
    joins = _joins(layout_id, root_path)
    references = _parse_references(document["reference"], seeds, pins, where)
    forbidden = _addresses(document["forbidden_entries"], where)
    dispatches = _dispatches(document["dispatch"], data, where) if "dispatch" in document else ()
    data_tables = (
        _data_tables(document["data_table"], data, where) if "data_table" in document else ()
    )
    reserved = _validate_seed_joins(seeds, joins, forbidden, where)
    known_code = set(reserved)
    known_code.update(site for seed in seeds for site in seed.sites)
    known_code.update(site for pair in joins for site in pair)
    _validate_contract_conflicts(reserved, known_code, dispatches, data_tables, where)
    paths = [
        path.relative_to(root_path),
        MERGES / f"{layout_id}.csv",
        repo.GHIDRA_PIN,
        *(Path(item) for item in BUILDERS),
        *(repo.GHIDRA_SCRIPTS / name for name in SCRIPTS),
        *execution_inputs(layout_id, root_path),
    ]
    plan_inputs = {item.as_posix(): repo.sha256_file(root_path / item) for item in paths}
    snapshots = {
        CONFIG_INPUT: _config_bytes(resolved_layout.id, root_path),
        CATALOG_INPUT: _catalog_bytes(resolved_layout, root_path),
        HOMOLOGY_INPUT: _homology_bytes(resolved_layout),
    }
    for key, payload in snapshots.items():
        plan_inputs[key] = hashlib.sha256(payload).hexdigest()
    sources: dict[str, Path] = {}
    if registry is not None:
        interp = repo.config(root_path)["l0"]["census"][layout_id]["interp"]
        plan_inputs[interp] = repo.sha256_file(Path(registry))
        sources[interp] = Path(registry).resolve()
    return Plan(
        resolved_layout.id,
        resolved_layout.image,
        expected_sha,
        size,
        seeds,
        pins,
        references,
        joins,
        forbidden,
        dict(sorted(plan_inputs.items())),
        dispatches,
        data_tables,
        sources,
        snapshots,
    )


def promote_directory(source: Path | str, target: Path | str) -> None:
    """Replace a verified directory, restoring the accepted one on rename failure.

    The backup stays on the same filesystem until the replacement succeeds.
    This is an exception rollback, not a multi-system or crash transaction.
    """
    source_path, target_path = Path(source), Path(target)
    if target_path.is_symlink():
        raise KbError(f"{target_path}: refusing a symlink output target")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{target_path.name}-promote-", dir=target_path.parent))
    replacement, backup = tmp / "replacement", tmp / "accepted"
    try:
        shutil.copytree(source_path, replacement)
        had_target = target_path.exists()
        if had_target:
            target_path.rename(backup)
        try:
            replacement.rename(target_path)
        except BaseException as failure:
            if had_target:
                try:
                    backup.rename(target_path)
                except OSError as rollback:
                    raise KbError(
                        f"promotion failed: {failure}; restore failed: {rollback}; "
                        f"accepted outputs remain at {backup}"
                    ) from rollback
            raise
    except BaseException:
        if not backup.exists():
            shutil.rmtree(tmp)
        raise
    shutil.rmtree(tmp)


def inputs(root: Path | str = repo.ROOT) -> list[str]:
    """Tracked inputs of configured preparation plans and registry validation."""
    root_path = Path(root)
    found: set[str] = set()
    known = repo.layouts(root_path)
    for path in sorted((root_path / SEEDS).glob("*.toml")):
        if path.stem not in known:
            raise KbError(f"{path}: preparation registry names an unknown layout")
        prepared = plan(path.stem, root_path)
        if prepared is not None:
            found.update(VIRTUAL_SOURCES.get(key, key) for key in prepared.inputs)
    return sorted(found)
