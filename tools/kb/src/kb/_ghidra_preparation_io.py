"""Wire serialization, receipt verification, and export checks for `kb.ghidra_preparation`."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from kb import l0_store, repo
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kb.ghidra_preparation import Plan

MERGES = Path("tools/ghidra/merges")
CONFIG_INPUT = f"{repo.CONFIG.as_posix()}#l0"
CATALOG_INPUT = f"{repo.CATALOG.as_posix()}#layout"
HOMOLOGY_INPUT = f"{repo.HOMOLOGY.as_posix()}#layout"
SNAPSHOT_SUFFIXES = {
    CONFIG_INPUT: ".l0.json",
    CATALOG_INPUT: ".catalog.json",
    HOMOLOGY_INPUT: ".homology.json",
}
VIRTUAL_SOURCES = {
    CONFIG_INPUT: repo.CONFIG.as_posix(),
    CATALOG_INPUT: repo.CATALOG.as_posix(),
    HOMOLOGY_INPUT: repo.HOMOLOGY.as_posix(),
}


def config_bytes(layout_id: str, root: Path) -> bytes:
    """Canonical export settings for `layout_id`; unrelated layouts and settings are not inputs."""
    settings = repo.config(root).get("l0")
    if not isinstance(settings, dict):
        raise KbError(f"{repo.CONFIG}: the output preparation requires [l0]")
    census = settings.get("census")
    if not isinstance(census, dict) or not isinstance(census.get(layout_id), dict):
        raise KbError(f"{repo.CONFIG}: [l0.census.{layout_id}] is missing")
    scoped = {key: value for key, value in settings.items() if key != "census"}
    scoped["census"] = {layout_id: census[layout_id]}
    return (json.dumps(scoped, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _wire_text(prepared: Plan, root: Path | str, run_id: str, wire: Path | str) -> str:
    """The complete session contract; only its run identity varies."""
    lines = [
        "schema\t1",
        f"layout\t{prepared.layout}",
        f"digest\t{prepared.digest}",
        f"image_sha256\t{prepared.image_sha256}",
        f"image_size\t{prepared.image_size}",
        f"run_id\t{run_id}",
    ]
    for path, digest in prepared.inputs.items():
        suffix = SNAPSHOT_SUFFIXES.get(path)
        absolute = str(
            Path(wire).with_suffix(suffix).resolve()
            if suffix is not None
            else prepared.sources.get(path) or Path(root).resolve() / path
        )
        if any(char in absolute for char in "\t\r\n"):
            raise KbError("preparation paths cannot contain tabs or line breaks")
        lines.append(f"input\t{path}\t{digest}\t{absolute}")
    for seed in prepared.seeds:
        lines.append(
            f"seed\t{seed.entry:08x}\t{seed.bytes}\t{seed.instructions}\t"
            f"{seed.ranges}\t{seed.instruction_sha256}"
        )
        lines += [f"site\t{seed.entry:08x}\t{site:08x}" for site in seed.sites]
        lines += [
            f"fragment\t{seed.entry:08x}\t{f.entry:08x}\t{f.instructions}\t{f.instruction_sha256}"
            for f in seed.fragments
        ]
    lines += [f"pin\t{address:08x}\t{value.hex()}" for address, value in prepared.pins]
    lines += [
        f"reference\t{owner:08x}\t{site:08x}\t{target:08x}\t{type_}"
        for owner, site, target, type_ in prepared.references
    ]
    lines += [f"join\t{entry:08x}\t{fragment:08x}" for entry, fragment in prepared.joins]
    lines += [f"forbidden\t{entry:08x}" for entry in prepared.forbidden_entries]
    for item in prepared.dispatches:
        lines.append(
            f"dispatch\t{item.entry:08x}\t{item.site:08x}\t{item.table:08x}\t"
            f"{item.table_end:08x}\t{item.former_entry:08x}\t{item.former_end:08x}\t"
            f"{item.former_instruction_sha256}\t{item.bytes}\t{len(item.sites)}\t"
            f"{len(item.ranges)}\t{item.instruction_sha256}"
        )
        lines += [
            f"dispatch_range\t{item.entry:08x}\t{start:08x}\t{end:08x}"
            for start, end in item.ranges
        ]
        lines += [f"dispatch_target\t{item.entry:08x}\t{target:08x}" for target in item.targets]
    for item in prepared.data_tables:
        lines.append(
            f"data_table\t{item.start:08x}\t{item.end:08x}\t{item.element}\t{item.sha256}\t"
            f"{item.former_entry:08x}\t{item.former_end:08x}\t{item.former_instruction_sha256}"
        )
    lines.append(f"merges\t{Path(root).resolve() / MERGES / (prepared.layout + '.csv')}")
    return "\n".join(lines) + "\n"


def _expected_snapshots(prepared: Plan, root: Path | str, where: Path | str) -> dict[str, bytes]:
    expected = {CONFIG_INPUT: config_bytes(prepared.layout, Path(root))}
    for key in (CATALOG_INPUT, HOMOLOGY_INPUT):
        payload = prepared.snapshots.get(key)
        if payload is None:
            raise KbError(f"{where}: preparation snapshot for {key} is missing")
        expected[key] = payload
    for key, payload in expected.items():
        if hashlib.sha256(payload).hexdigest() != prepared.inputs.get(key):
            raise KbError(f"{where}: the preparation snapshot for {key} is stale")
    return expected


def write_plan(prepared: Plan, target: Path | str, root: Path | str = repo.ROOT) -> None:
    """Write a plan and checked virtual-input snapshots for the primary script."""
    expected = _expected_snapshots(prepared, root, target)
    for key, suffix in SNAPSHOT_SUFFIXES.items():
        Path(target).with_suffix(suffix).write_bytes(expected[key])
    Path(target).write_text(_wire_text(prepared, root, uuid.uuid4().hex, target))


def verify_wire(prepared: Plan, wire: Path | str, root: Path | str = repo.ROOT) -> None:
    """Refuse a kept plan whose contract differs despite current input digests."""
    try:
        text = Path(wire).read_text()
    except OSError as error:
        raise KbError(f"{wire}: the session preparation plan is missing") from error
    expected = _expected_snapshots(prepared, root, wire)
    for key, suffix in SNAPSHOT_SUFFIXES.items():
        try:
            snapshot = Path(wire).with_suffix(suffix).read_bytes()
        except OSError as error:
            raise KbError(f"{wire}: the preparation snapshot {suffix} is missing") from error
        if snapshot != expected[key]:
            raise KbError(f"{wire}: the preparation snapshot {suffix} changed")
    ids = [line.split("\t", 1)[1] for line in text.splitlines() if line.startswith("run_id\t")]
    if (
        len(ids) != 1
        or re.fullmatch(r"[0-9a-f]{32}", ids[0]) is None
        or text != _wire_text(prepared, root, ids[0], wire)
    ):
        raise KbError(f"{wire}: the session preparation contract is stale or changed")


def session(
    prepared: Plan | None,
    wire: Path | str,
    receipt: Path | str,
    arguments: list[str],
    outputs: Sequence[str],
) -> list[str]:
    """Prepare and seal one primary session around its unchanged output scripts."""
    if prepared is None:
        return arguments
    return [
        "-postScript",
        "PrepareProgram.java",
        "prepare",
        str(wire),
        str(receipt),
        *outputs,
        *arguments,
        "-postScript",
        "PrepareProgram.java",
        "seal",
        str(wire),
        str(receipt),
        *outputs,
    ]


def verify_receipt(
    prepared: Plan,
    path: Path | str,
    outputs: Iterable[str],
    *,
    wire: Path | str | None = None,
    root: Path | str = repo.ROOT,
) -> dict[str, object]:
    """Refuse an unsealed, stale, partial, or modified session result."""
    try:
        receipt = json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        raise KbError(f"{path}: preparation receipt is missing or invalid") from error
    if not isinstance(receipt, dict):
        raise KbError(f"{path}: preparation receipt is not an object")
    if (
        receipt.get("schema_version") != 1
        or receipt.get("complete") is not True
        or receipt.get("preserved") is not True
        or receipt.get("digest") != prepared.digest
        or receipt.get("image_sha256") != prepared.image_sha256
        or receipt.get("current_sha256") != prepared.image_sha256
        or receipt.get("layout") != prepared.layout
    ):
        raise KbError(f"{path}: preparation receipt is stale or unsuccessful")
    if wire is not None:
        verify_wire(prepared, wire, root)
        if receipt.get("wire_sha256") != repo.sha256_file(Path(wire)):
            raise KbError(f"{path}: preparation receipt belongs to another session")
    recorded = receipt.get("outputs")
    if not isinstance(recorded, dict) or set(recorded) != set(outputs):
        raise KbError(f"{path}: preparation receipt has another output set")
    for name, digest in recorded.items():
        target = Path(path).parent / name
        if not target.is_file() or repo.sha256_file(target) != digest:
            raise KbError(f"{path}: sealed output {name} is missing or changed")
    return {str(k): v for k, v in receipt.items()}


def verify_stage(
    prepared: Plan | None,
    stage: Path | str,
    groups: Sequence[Iterable[str]],
    root: Path | str = repo.ROOT,
) -> None:
    """Verify every independently prepared core or census session of a raw stage.

    Group numbering matches the primary export session order. No accepted
    target is changed, and stale stages cannot acquire current input hashes.
    """
    if prepared is None:
        return
    stage_path = Path(stage)
    for number, outputs in enumerate(groups, 1):
        verify_receipt(
            prepared,
            stage_path / f"preparation-{number}.json",
            outputs,
            wire=stage_path / f"preparation-{number}.tsv",
            root=root,
        )


def _check_export_seeds(
    prepared: Plan,
    data: bytes,
    funcs: set[int],
    signatures: dict[int, dict[str, str]],
    bodies_and_holders: tuple[dict[int, set[int]], dict[int, set[int]]],
) -> None:
    bodies, holders = bodies_and_holders
    for seed in prepared.seeds:
        row = signatures.get(seed.entry, {})
        if (
            seed.entry not in funcs
            or row.get("exact_sha256") != seed.instruction_sha256
            or row.get("size") != str(seed.bytes)
            or row.get("instructions") != str(seed.instructions)
            or len(bodies.get(seed.entry, set())) != seed.instructions
            or not {seed.entry, *seed.sites} <= bodies.get(seed.entry, set())
        ):
            raise KbError(f"prepared export lacks the reviewed body of {seed.entry:08x}")
        body = sorted(bodies[seed.entry])
        if any(holders.get(site) != {seed.entry} for site in body):
            raise KbError(f"prepared export has overlapping owners for {seed.entry:08x}")
        ranges = sum(index == 0 or site != body[index - 1] + 2 for index, site in enumerate(body))
        exact = hashlib.sha256(b"".join(data[site : site + 2] for site in body)).hexdigest()
        if ranges != seed.ranges or exact != seed.instruction_sha256:
            raise KbError(f"prepared instruction sites differ for {seed.entry:08x}")
    for entry, fragment in prepared.joins:
        if entry not in funcs or fragment in funcs or fragment not in bodies.get(entry, set()):
            raise KbError(f"prepared export lacks the reviewed join {entry:08x}/{fragment:08x}")


def _check_export_dispatches_and_tables(
    prepared: Plan,
    funcs: set[int],
    signatures: dict[int, dict[str, str]],
    bodies: dict[int, set[int]],
    holders: dict[int, set[int]],
) -> None:
    for item in prepared.dispatches:
        row = signatures.get(item.entry, {})
        if (
            item.entry not in funcs
            or item.former_entry in funcs
            or row.get("exact_sha256") != item.instruction_sha256
            or row.get("size") != str(item.bytes)
            or row.get("instructions") != str(len(item.sites))
            or bodies.get(item.entry) != item.sites
            or any(holders.get(site) != {item.entry} for site in item.sites)
            or any(site in holders for site in range(item.table, item.table_end, 2))
        ):
            raise KbError(f"prepared export lacks the reviewed dispatch body {item.entry:08x}")
    for table in prepared.data_tables:
        if any(table.start <= entry < table.end for entry in funcs) or any(
            table.start <= site < table.end for site in holders
        ):
            raise KbError(f"prepared export retains executable data table at {table.start:08x}")


def check_exports(prepared: Plan, directory: Path | str, root: Path | str = repo.ROOT) -> None:
    """Check exact seed bodies, cited owners, direct references, and entry limits."""

    def records(name: str) -> list[dict[str, str]]:
        with (Path(directory) / name).open(newline="") as source:
            return list(csv.DictReader(source))

    data = repo.images(Path(root))[prepared.image].path.read_bytes()
    if hashlib.sha256(data).hexdigest() != prepared.image_sha256:
        raise KbError("prepared export belongs to changed image bytes")
    funcs = {int(row["addr"], 16) for row in records("funcs.csv")}
    if set(prepared.forbidden_entries) & funcs:
        raise KbError("prepared export contains an unreviewed outside-function entry")
    signatures = {int(row["addr"], 16): row for row in records("function_signatures.csv")}
    func_ranges = l0_store.read_ranges(directory)
    bodies: dict[int, set[int]] = {}
    holders: dict[int, set[int]] = {}
    for owner, addrs in l0_store.expand_ranges(func_ranges, data).items():
        bodies[owner] = set(addrs)
        for site in addrs:
            holders.setdefault(site, set()).add(owner)
    _check_export_seeds(prepared, data, funcs, signatures, (bodies, holders))
    _check_export_dispatches_and_tables(prepared, funcs, signatures, bodies, holders)
    references = {
        (int(ref.func_addr, 16), int(ref.ins_addr, 16), int(ref.ref_addr, 16), ref.ref_type)
        for ref in l0_store.iter_references_from_dir(
            directory,
            data=data,
            ranges=func_ranges,
            need_ordinal=False,
            include_pool_reads=True,
            include_flow_refs=True,
            root=root,
        )
    }
    for owner, site, target, type_ in prepared.references:
        if not any((owner, site, target) == row[:3] and type_ in row[3] for row in references):
            raise KbError(f"prepared export lacks {type_} at {site:08x}")
    for item in prepared.dispatches:
        if any(
            (item.entry, item.site, target, "computed_jump") not in references
            for target in item.targets
        ):
            raise KbError(f"prepared export lacks computed dispatch flow at {item.site:08x}")
