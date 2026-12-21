"""Single annotation source for exact-code ROMs without copying defs/<rom>.*.

The code structure of a ROM is the L0 of its layout in `l0/<layout>/`, and the
curated function names of the layout are in `tools/ghidra/symbols/<layout>.csv`.
"""

from __future__ import annotations

import csv
import hashlib
import itertools
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from kb import l0 as kb_l0
from kb import repo as kb_repo

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY = ROOT / "rom-images" / "homology.toml"
IMAGE_REGISTRY = ROOT / "rom-images" / "roms.csv"
L0_ROOT = Path("l0")
SYMBOL_ROOT = Path("tools/ghidra/symbols")
SYMBOL_HEADER = "addr,name,note"
# Machine-local research exports: decompilations, listings, and the review
# inputs that L0 does not carry, such as diagnostic_refs.csv.
EXPORT_ROOT = Path("~/tools/ghidra-projects").expanduser()
EXACT_EXPORT_NAMES = {
    "JK08A": "export-JK08A-exact",
}
ROM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
ADDRESS_RE = re.compile(r"^[0-9a-f]{8}$")
FUNCTION_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PROSE_FIELDS = {
    "Func": frozenset({"semantics", "contract", "note"}),
    "Reg": frozenset({"semantics", "units", "note"}),
    "Map": frozenset({"semantics", "units", "note"}),
    "Axis": frozenset({"kind", "units", "note"}),
    "DiagnosticBinding": frozenset({"note"}),
}


class SourceModelError(ValueError):
    pass


@dataclass(frozen=True)
class SourceModel:
    target: str
    source: str
    kind: str
    target_sha256: str = ""
    source_sha256: str = ""
    ranges: tuple[str, ...] = ()
    evidence: str = ""

    @property
    def inherited(self) -> bool:
        return self.target != self.source


def _read_image_digests(path: str | Path) -> dict[str, str]:
    path = Path(path)
    if not path.is_file():
        return {}
    digests: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rom = (row.get("rom") or "").strip()
            sha = (row.get("sha256") or "").strip()
            if rom and sha:
                digests[rom] = sha
    return digests


def _read_homology(path: str | Path) -> tuple[Path, dict[str, object]]:
    path = Path(path)
    try:
        with path.open("rb") as fh:
            document = tomllib.load(fh)
    except OSError as error:
        raise SourceModelError(f"ROM homology registry not found: {path}") from error
    families = document.get("family", {})
    if not isinstance(families, dict):
        raise SourceModelError(f"{path}: family must be a TOML table")
    return path, cast("dict[str, object]", families)


def _parse_ranges(path: Path, context: str, ranges: object) -> tuple[str, ...]:
    if not isinstance(ranges, list) or not ranges:
        raise SourceModelError(f"{path}: {context}.exact_ranges must be a nonempty array")
    parsed_ranges: list[tuple[int, int, str]] = []
    valid_strings: list[str] = []
    for value in ranges:
        if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]+:0x[0-9a-fA-F]+", value):
            raise SourceModelError(
                f"{path}: {context}.exact_ranges contains invalid value {value!r}"
            )
        start_text, end_text = value.split(":", 1)
        start, end = int(start_text, 16), int(end_text, 16)
        if start >= end:
            raise SourceModelError(f"{path}: {context}.exact_ranges contains empty range {value}")
        parsed_ranges.append((start, end, value))
        valid_strings.append(value)
    ordered = sorted(parsed_ranges)
    if parsed_ranges != ordered or any(
        left[1] > right[0] for left, right in itertools.pairwise(ordered)
    ):
        raise SourceModelError(f"{path}: {context}.exact_ranges are unordered or overlap")
    return tuple(valid_strings)


def _add_family_entries(
    path: Path,
    family_name: str,
    row: object,
    digests: Mapping[str, str],
    entries: dict[str, SourceModel],
) -> None:
    if not isinstance(row, dict):
        raise SourceModelError(f"{path}: invalid family.{family_name} entry")
    if row.get("kind") != "exact-code" or not row.get("same_address_inheritance"):
        return
    context = f"family.{family_name}"
    canonical = row.get("canonical")
    if not isinstance(canonical, str) or not ROM_RE.fullmatch(canonical):
        raise SourceModelError(f"{path}: {context}.canonical is not a ROM label")
    members = row.get("members")
    if not isinstance(members, list) or not members or canonical not in members:
        raise SourceModelError(f"{path}: {context}.members must include canonical {canonical!r}")
    ranges = _parse_ranges(path, context, row.get("exact_ranges"))
    evidence = row.get("evidence", "")
    if not isinstance(evidence, str) or not evidence.strip():
        raise SourceModelError(f"{path}: {context}.evidence is empty")
    source_sha = digests.get(canonical, "")
    for member in members:
        if not isinstance(member, str) or not ROM_RE.fullmatch(member):
            raise SourceModelError(
                f"{path}: {context}.members contains invalid ROM label {member!r}"
            )
        if member == canonical:
            continue
        if member in entries:
            raise SourceModelError(
                f"{path}: ROM {member} inherits from more than one exact-code family"
            )
        entries[member] = SourceModel(
            target=member,
            source=canonical,
            kind="exact-code",
            target_sha256=digests.get(member, ""),
            source_sha256=source_sha,
            ranges=ranges,
            evidence=evidence,
        )


def read_registry(
    path: str | Path = DEFAULT_REGISTRY,
    image_registry: str | Path | None = None,
) -> dict[str, SourceModel]:
    """Derive exact-code inheritance entries from ``rom-images/homology.toml``."""
    registry_path, families = _read_homology(path)
    if image_registry is None:
        image_registry = (
            IMAGE_REGISTRY
            if registry_path.resolve() == DEFAULT_REGISTRY.resolve()
            else registry_path.with_name("roms.csv")
        )
    digests = _read_image_digests(image_registry)
    entries: dict[str, SourceModel] = {}
    for family_name, row in families.items():
        _add_family_entries(registry_path, family_name, row, digests, entries)

    chained = sorted(target for target, model in entries.items() if model.source in entries)
    if chained:
        raise SourceModelError(
            f"{registry_path}: inheritance chains are forbidden; targets: {chained}"
        )
    return entries


def resolve(
    rom: str,
    path: str | Path = DEFAULT_REGISTRY,
    image_registry: str | Path | None = None,
) -> SourceModel:
    if not isinstance(rom, str) or not ROM_RE.fullmatch(rom):
        raise SourceModelError(f"invalid ROM label {rom!r}")
    return read_registry(path, image_registry=image_registry).get(
        rom,
        SourceModel(target=rom, source=rom, kind="canonical"),
    )


def default_export_dir(rom: str) -> Path:
    """Return the machine-local research export directory for a ROM label."""
    if not isinstance(rom, str) or not ROM_RE.fullmatch(rom):
        raise SourceModelError(f"invalid ROM label {rom!r}")
    return EXPORT_ROOT / EXACT_EXPORT_NAMES.get(rom, f"export-{rom}")


def layout_of(rom: str, root: Path = ROOT) -> str:
    """Return the id of the layout whose L0 holds the code of a ROM.

    A family that inherits addresses has one layout for all its members;
    every other family has one layout per member.
    """
    if not isinstance(rom, str) or not ROM_RE.fullmatch(rom):
        raise SourceModelError(f"invalid ROM label {rom!r}")
    for layout in kb_repo.layouts(root).values():
        if rom in layout.images:
            return str(layout.id)
    raise SourceModelError(f"ROM {rom} belongs to no layout of rom-images/homology.toml")


def has_l0(rom: str, root: Path = ROOT) -> bool:
    """Return whether the layout of a ROM carries a tracked L0 export."""
    return bool(kb_repo.layout(layout_of(rom, root), root).has_l0)


def l0_dir(rom: str, root: Path = ROOT) -> Path:
    """Return the tracked L0 directory of a ROM's layout."""
    return root / L0_ROOT / layout_of(rom, root)


def verify_l0(rom: str, root: Path = ROOT) -> None:
    """Hold the L0 of a ROM's layout to its manifest, the pins, and the catalog."""
    if not has_l0(rom, root):
        return
    failures = kb_l0.check_all(root, only={layout_of(rom, root)})
    if failures:
        raise SourceModelError(
            "L0 check failed: " + "; ".join(str(failure) for failure in failures[:5])
        )


def _parse_symbol_row(
    line: str,
    where: str,
    layout: str,
    entries: set[str],
    names: dict[str, str],
) -> tuple[str, str]:
    fields = line.split(",")
    if len(fields) != 3:
        raise SourceModelError(f"{where}: expected addr,name,note without commas in note")
    addr, name, _ = fields
    if not ADDRESS_RE.fullmatch(addr):
        raise SourceModelError(f"{where}: addr is not eight lowercase hexadecimal digits")
    if not FUNCTION_NAME_RE.fullmatch(name):
        raise SourceModelError(f"{where}: invalid function name {name!r}")
    if addr not in entries:
        raise SourceModelError(f"{where}: {addr} is not a function entry of l0/{layout}")
    if addr in names:
        raise SourceModelError(f"{where}: {addr} is named twice")
    if name in names.values():
        raise SourceModelError(f"{where}: {name} names two functions")
    return addr, name


def function_names(rom: str, root: Path = ROOT) -> dict[str, str]:
    """Return {entry address: curated name} of the layout of a ROM.

    Every row names a function entry of the layout's L0 once, and every name
    is unique. A layout without a registry has no curated names.
    """
    layout = layout_of(rom, root)
    path = root / SYMBOL_ROOT / f"{layout}.csv"
    if not path.exists():
        return {}
    with (root / L0_ROOT / layout / "funcs.csv").open(newline="", encoding="utf-8") as source:
        entries = {str(row["addr"]) for row in csv.DictReader(source)}
    names: dict[str, str] = {}
    header = False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        where = f"{path.relative_to(root)}:{number}"
        if not line.strip() or line.startswith("#"):
            continue
        if not header:
            if line != SYMBOL_HEADER:
                raise SourceModelError(f"{where}: header must be {SYMBOL_HEADER}")
            header = True
            continue
        addr, name = _parse_symbol_row(line, where, layout, entries, names)
        names[addr] = name
    if not header:
        raise SourceModelError(f"{path.relative_to(root)}: header {SYMBOL_HEADER} is missing")
    return names


def function_name(names: Mapping[str, str], addr: str) -> str:
    """Return the curated name of a function entry or its generated name."""
    return names.get(addr, f"FUN_{addr}")


def definition_paths(model: SourceModel, root: Path = ROOT) -> dict[str, Path]:
    defs = root / "defs" / "registries"
    return {
        "Func": defs / f"{model.source}.funcs.csv",
        "Reg": defs / f"{model.source}.vars.csv",
        "Map": defs / f"{model.source}.findings.csv",
        "Axis": defs / f"{model.source}.axes.csv",
        "Interp": defs / f"{model.source}.interp.csv",
        "DiagnosticBinding": defs / f"{model.source}.diagnostic-bindings.csv",
    }


def materialize_rows(
    model: SourceModel,
    label: str,
    rows: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Substitute the target label only in human-readable shared-source fields."""
    if not model.inherited:
        return [dict(row) for row in rows]
    fields = PROSE_FIELDS.get(label, ())
    return [
        {
            key: (
                value.replace(model.source, model.target)
                if key in fields and isinstance(value, str)
                else value
            )
            for key, value in row.items()
        }
        for row in rows
    ]


def _load_image_registry_by_rom(path: Path) -> dict[str, dict[str, str]]:
    try:
        with path.open(newline="", encoding="utf-8") as fh:
            rows = [{str(k): str(v) for k, v in row.items()} for row in csv.DictReader(fh)]
    except OSError as error:
        raise SourceModelError(f"image registry not found: {path}") from error
    by_rom: dict[str, dict[str, str]] = {}
    for row in rows:
        rom = row.get("rom", "")
        if not rom:
            continue
        if rom in by_rom:
            raise SourceModelError(f"{path}: ROM {rom} is declared more than once")
        by_rom[rom] = row
    return by_rom


def _verify_exact_ranges(model: SourceModel, target_data: bytes, source_data: bytes) -> None:
    for value in model.ranges:
        start_text, end_text = value.split(":", 1)
        start, end = int(start_text, 16), int(end_text, 16)
        if end > len(target_data) or end > len(source_data):
            raise SourceModelError(f"exact-code range {value} exceeds one of the images")
        if target_data[start:end] != source_data[start:end]:
            raise SourceModelError(
                f"exact-code range {value} differs between {model.target}/{model.source}"
            )


def verify_image_binding(model: SourceModel, path: str | Path = IMAGE_REGISTRY) -> None:
    """Bind an exact-code relationship to specific images, not only labels."""
    if not model.inherited:
        return
    registry_path = Path(path)
    by_rom = _load_image_registry_by_rom(registry_path)
    expected = {
        model.target: model.target_sha256 or by_rom.get(model.target, {}).get("sha256", ""),
        model.source: model.source_sha256 or by_rom.get(model.source, {}).get("sha256", ""),
    }
    bad = [
        f"{rom}: registry={by_rom.get(rom, {}).get('sha256')!r}, inheritance={digest!r}"
        for rom, digest in expected.items()
        if not SHA256_RE.fullmatch(digest) or by_rom.get(rom, {}).get("sha256") != digest
    ]
    if bad:
        raise SourceModelError(
            "exact-code inheritance does not match the image registry: " + "; ".join(bad)
        )
    images: dict[str, bytes] = {}
    for rom, digest in expected.items():
        image_path = registry_path.parent / by_rom[rom]["path"]
        try:
            data = image_path.read_bytes()
        except OSError as error:
            raise SourceModelError(f"exact-code ROM image not found: {image_path}") from error
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest:
            raise SourceModelError(f"{image_path}: SHA-256 is {actual}, expected {digest}")
        images[rom] = data
    _verify_exact_ranges(model, images[model.target], images[model.source])
