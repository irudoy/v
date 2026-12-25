"""Measure exact and address-independent similarity across stock flash ROMs."""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import re
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from romcore._rom_homology_audit import (  # noqa: E402
    CALIBRATION_END,
    CALIBRATION_OFFSET,
    CSV_FIELDS,
    IDENTITY_BLOCKS,
    IDENTITY_WIDTH,
    PART_IDENTITY_HEADER,
    RETAINED_VECTOR_SUM16_IDS,
    SH7058_SIZE,
    SH7059_SIZE,
    STAGE_ACTIVE,
    STAGE_PARKED,
    STAGES,
    SUPPORTED_FLASH_SIZES,
    SWID_RE,
    ChecksumAudit,
    HomologyError,
    Image,
    PairMetrics,
    Settings,
    _find_runtime_a,
    _find_runtime_b_end,
    _hex_or_empty,
    _meaningful,
    _offset_metrics,
    _ratio,
    _sum16,
    _u16,
    _u32,
    audit_checksums,
    extract_software_ids,
    measure_pairs,
    read_identity,
    render_csv,
    select_pairs,
    source_windows,
    target_window_index,
)

ROOT = Path(__file__).resolve().parents[4]

__all__ = [
    "CALIBRATION_END",
    "CALIBRATION_OFFSET",
    "CSV_FIELDS",
    "DEFAULT_OUTPUT",
    "HOMOLOGY_REGISTRY",
    "IDENTITY_BLOCKS",
    "IDENTITY_WIDTH",
    "IMAGE_REGISTRY",
    "LAYOUT_RE",
    "PART_IDENTITY_HEADER",
    "RANGE_RE",
    "RETAINED_VECTOR_SUM16_IDS",
    "ROM_DIR",
    "ROOT",
    "SH7058_SIZE",
    "SH7059_SIZE",
    "STAGES",
    "STAGE_ACTIVE",
    "STAGE_PARKED",
    "SUPPORTED_FLASH_SIZES",
    "SWID_RE",
    "ChecksumAudit",
    "HomologyError",
    "Image",
    "PairMetrics",
    "Settings",
    "_find_runtime_a",
    "_find_runtime_b_end",
    "_hex_or_empty",
    "_meaningful",
    "_offset_metrics",
    "_ratio",
    "_sum16",
    "_u16",
    "_u32",
    "anchor_labels",
    "audit_checksums",
    "build_report",
    "check_report",
    "extract_software_ids",
    "load_homology",
    "load_images",
    "main",
    "measure_pairs",
    "read_identity",
    "render_csv",
    "select_pairs",
    "source_windows",
    "target_window_index",
    "validate_families",
    "validate_layouts",
    "validate_parked",
    "validate_relationships",
    "validate_software_ids",
]


ROM_DIR = ROOT / "rom-images"
IMAGE_REGISTRY = ROM_DIR / "roms.csv"
HOMOLOGY_REGISTRY = ROM_DIR / "homology.toml"
DEFAULT_OUTPUT = ROM_DIR / "homology.csv"
RANGE_RE = re.compile(r"0x([0-9a-fA-F]+):0x([0-9a-fA-F]+)")
LAYOUT_RE = re.compile(r"[0-9a-z]{2,8}")


def _rom_label(registry_path: str) -> str:
    name = Path(registry_path).name
    if not name.endswith("-stock.bin"):
        raise HomologyError(f"{registry_path}: not a stock flash image")
    token = name.split("-", 1)[0]
    if not token.startswith("1") or len(token) == 1:
        raise HomologyError(f"{registry_path}: cannot derive the ROM label")
    return token[1:]


def _row_stage(row: Mapping[str, str], *, has_stage: bool, path: Path) -> str:
    if not has_stage:
        return STAGE_ACTIVE
    stage = (row.get("stage") or "").strip()
    if stage not in STAGES:
        raise HomologyError(
            f"{path}: {row.get('path', '')}: invalid stage {stage!r}; "
            f"expected one of {sorted(STAGES)}"
        )
    return stage


_SHA256_CACHE: dict[tuple[Path, int, int], str] = {}
_SHA256_CACHE_MAX = 512


def _read_image_and_sha256(image_path: Path) -> tuple[bytes, str]:
    resolved = image_path.resolve()
    st = resolved.stat()
    data = resolved.read_bytes()
    if len(data) != st.st_size:
        return data, hashlib.sha256(data).hexdigest()
    key = (resolved, st.st_mtime_ns, st.st_size)
    actual = _SHA256_CACHE.get(key)
    if actual is None:
        actual = hashlib.sha256(data).hexdigest()
        if len(_SHA256_CACHE) >= _SHA256_CACHE_MAX:
            _SHA256_CACHE.clear()
        _SHA256_CACHE[key] = actual
    return data, actual


def _load_stock_image_row(
    row: Mapping[str, str],
    *,
    has_stage: bool,
    include_parked: bool,
    path: Path,
    seen_labels: set[str],
) -> Image | None:
    registry_path = row.get("path", "")
    if not registry_path.endswith("-stock.bin"):
        if has_stage and (row.get("stage") or "").strip():
            raise HomologyError(f"{path}: {registry_path}: non-flash entry must leave stage empty")
        return None
    label = _rom_label(registry_path)
    declared_rom = (row.get("rom") or "").strip()
    if declared_rom and declared_rom != label:
        raise HomologyError(
            f"{path}: {registry_path}: rom={declared_rom!r} differs from filename label {label!r}"
        )
    if label in seen_labels:
        raise HomologyError(f"{path}: duplicate stock ROM label {label}")
    seen_labels.add(label)
    stage = _row_stage(row, has_stage=has_stage, path=path)
    if stage == STAGE_PARKED and not include_parked:
        return None
    image_path = path.parent / registry_path
    try:
        data, actual = _read_image_and_sha256(image_path)
    except OSError as error:
        raise HomologyError(f"stock ROM not found: {image_path}") from error
    expected = row.get("sha256", "")
    if actual != expected:
        raise HomologyError(f"{image_path}: SHA-256 is {actual}, expected {expected}")
    return Image(
        label=label,
        path=image_path,
        registry_path=registry_path,
        sha256=actual,
        data=data,
        stage=stage,
    )


def load_images(
    path: Path | str = IMAGE_REGISTRY,
    *,
    include_parked: bool = False,
) -> dict[str, Image]:
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            fieldnames = tuple(reader.fieldnames or ())
            rows = [{str(k): str(v) for k, v in row.items()} for row in reader]
    except OSError as error:
        raise HomologyError(f"image registry not found: {path}") from error

    has_stage = "stage" in fieldnames
    images: dict[str, Image] = {}
    seen_labels: set[str] = set()
    for row in rows:
        image = _load_stock_image_row(
            row,
            has_stage=has_stage,
            include_parked=include_parked,
            path=path,
            seen_labels=seen_labels,
        )
        if image is not None:
            images[image.label] = image
    if not images:
        raise HomologyError(f"{path}: no stock flash images")
    return images


def _parse_settings(raw: Mapping[str, object], path: Path) -> Settings:
    required = {
        "code_start",
        "window_size",
        "source_stride",
        "target_stride",
        "page_size",
        "min_distinct_bytes",
        "max_dominant_fraction",
    }
    if set(raw) != required:
        raise HomologyError(
            f"{path}: [analysis] fields differ; "
            f"missing={sorted(required - set(raw))}; "
            f"extra={sorted(set(raw) - required)}"
        )
    int_fields = (
        "code_start",
        "window_size",
        "source_stride",
        "target_stride",
        "page_size",
        "min_distinct_bytes",
    )
    ints: dict[str, int] = {}
    for field in int_fields:
        value = raw[field]
        if type(value) is not int:
            raise HomologyError(f"{path}: invalid analysis settings")
        ints[field] = value
    frac = raw["max_dominant_fraction"]
    if isinstance(frac, bool) or not isinstance(frac, (int, float)):
        raise HomologyError(f"{path}: invalid analysis settings")
    settings = Settings(
        code_start=ints["code_start"],
        window_size=ints["window_size"],
        source_stride=ints["source_stride"],
        target_stride=ints["target_stride"],
        page_size=ints["page_size"],
        min_distinct_bytes=ints["min_distinct_bytes"],
        max_dominant_fraction=float(frac),
    )
    if (
        settings.code_start < 0
        or settings.window_size <= 0
        or settings.source_stride <= 0
        or settings.target_stride <= 0
        or settings.page_size <= 0
        or not 1 <= settings.min_distinct_bytes <= 256
        or not 0 < settings.max_dominant_fraction <= 1
    ):
        raise HomologyError(f"{path}: invalid analysis settings")
    return settings


def load_homology(
    path: Path | str = HOMOLOGY_REGISTRY,
    *,
    text: str | None = None,
) -> tuple[Settings, dict[str, dict[str, object]], object]:
    path = Path(path)
    try:
        if text is None:
            with path.open("rb") as source:
                document = tomllib.load(source)
        else:
            document = tomllib.loads(text)
    except OSError as error:
        raise HomologyError(f"homology registry not found: {path}") from error
    if document.get("schema_version") != 1:
        raise HomologyError(f"{path}: unsupported schema_version")
    raw = document.get("analysis")
    if not isinstance(raw, dict):
        raise HomologyError(f"{path}: missing [analysis]")
    settings = _parse_settings(raw, path)
    families = document.get("family")
    if not isinstance(families, dict) or not families:
        raise HomologyError(f"{path}: no [family.*] declarations")
    typed_families: dict[str, dict[str, object]] = {}
    for key, row in families.items():
        if not isinstance(row, dict):
            raise HomologyError(f"{path} [family.{key}]: expected a table")
        typed_families[str(key)] = cast("dict[str, object]", row)
    relationships = cast("object", document.get("relationship", []))
    return settings, typed_families, relationships


def _parse_range(value: str, context: str) -> tuple[int, int]:
    match = RANGE_RE.fullmatch(value)
    if not match:
        raise HomologyError(f"{context}: invalid range {value!r}")
    start, end = (int(item, 16) for item in match.groups())
    if start >= end:
        raise HomologyError(f"{context}: empty range {value}")
    return start, end


def validate_layouts(row: Mapping[str, object], context: str, seen: set[str]) -> None:
    """Hold the layouts of a family to its members and its inheritance.

    A family that inherits addresses has one layout whose L0 image is the
    canonical member; every other family has one layout per member.
    """
    layouts = row["layouts"]
    members = row["members"]
    if not isinstance(layouts, dict) or not layouts or not isinstance(members, list):
        raise HomologyError(f"{context}: layouts must be a nonempty inline table")
    for layout, image in layouts.items():
        if not isinstance(layout, str) or not LAYOUT_RE.fullmatch(layout):
            raise HomologyError(f"{context}: invalid layout id {layout!r}")
        if layout in seen:
            raise HomologyError(f"{context}: layout {layout} is declared twice")
        seen.add(layout)
        if image not in members:
            raise HomologyError(f"{context}: layout {layout} image {image} is not a member")
    images = list(layouts.values())
    if row["same_address_inheritance"]:
        if images != [row["canonical"]]:
            raise HomologyError(
                f"{context}: an inheriting family has one layout of its canonical ROM"
            )
    elif sorted(images) != sorted(members):
        raise HomologyError(f"{context}: every member needs its own layout")


def _validate_family_members(
    row: Mapping[str, object],
    context: str,
    active_images: Mapping[str, Image],
    parked_labels: set[str],
) -> list[str]:
    members = row["members"]
    if (
        not isinstance(members, list)
        or not members
        or any(not isinstance(item, str) for item in members)
        or len(set(members)) != len(members)
    ):
        raise HomologyError(f"{context}: members must be a unique nonempty array")
    member_names = [str(item) for item in members]
    parked_members = sorted(set(member_names) & parked_labels)
    if parked_members:
        raise HomologyError(f"{context}: parked ROMs cannot belong to a family {parked_members}")
    missing_images = sorted(set(member_names) - set(active_images))
    if missing_images:
        raise HomologyError(f"{context}: unknown members {missing_images}")
    if row["canonical"] not in member_names:
        raise HomologyError(f"{context}: canonical ROM is not a member")
    return member_names


def _validate_family_metadata(
    row: Mapping[str, object],
    context: str,
    active_images: Mapping[str, Image],
    parked_labels: set[str],
) -> list[str]:
    allowed_kinds = {"exact-code", "near-code", "distinct-code"}
    required = {
        "kind",
        "members",
        "canonical",
        "mcu",
        "flash_size",
        "software_ids",
        "same_address_inheritance",
        "layouts",
        "evidence",
    }
    optional = {"calibration_region", "exact_ranges", "l0", "homology_anchor"}
    unknown = set(row) - required - optional
    missing = required - set(row)
    if missing or unknown:
        raise HomologyError(
            f"{context}: fields differ; missing={sorted(missing)}; extra={sorted(unknown)}"
        )
    if "l0" in row and type(row["l0"]) is not bool:
        raise HomologyError(f"{context}: l0 must be a boolean")
    if "homology_anchor" in row and type(row["homology_anchor"]) is not bool:
        raise HomologyError(f"{context}: homology_anchor must be a boolean")
    if row["kind"] not in allowed_kinds:
        raise HomologyError(f"{context}: unsupported kind {row['kind']!r}")
    member_names = _validate_family_members(row, context, active_images, parked_labels)
    mcu = row["mcu"]
    flash_size = row["flash_size"]
    software_ids = row["software_ids"]
    evidence = row["evidence"]
    if (
        not isinstance(mcu, str)
        or not mcu.strip()
        or type(flash_size) is not int
        or not isinstance(software_ids, list)
        or any(not isinstance(item, str) or not item.strip() for item in software_ids)
        or type(row["same_address_inheritance"]) is not bool
        or not isinstance(evidence, str)
        or not evidence.strip()
    ):
        raise HomologyError(f"{context}: invalid family metadata")
    if any(len(active_images[item].data) != flash_size for item in member_names):
        raise HomologyError(f"{context}: member size differs from flash_size")
    return member_names


def _validate_family_ranges(
    row: Mapping[str, object],
    context: str,
    members: Sequence[str],
    active_images: Mapping[str, Image],
) -> None:
    exact_ranges = row.get("exact_ranges", [])
    calibration_region = row.get("calibration_region")
    if row["kind"] != "exact-code":
        if exact_ranges or calibration_region:
            raise HomologyError(f"{context}: only exact-code families may declare exact ranges")
        return
    if (
        not isinstance(exact_ranges, list)
        or not exact_ranges
        or not isinstance(calibration_region, str)
        or not calibration_region
    ):
        raise HomologyError(
            f"{context}: exact-code families require exact_ranges and calibration_region"
        )
    canonical_label = str(row["canonical"])
    canonical = active_images[canonical_label].data
    parsed = [_parse_range(str(value), f"{context}.exact_ranges") for value in exact_ranges]
    if parsed != sorted(parsed) or any(
        left[1] > right[0] for left, right in itertools.pairwise(parsed)
    ):
        raise HomologyError(f"{context}: exact_ranges overlap or are unordered")
    _parse_range(calibration_region, f"{context}.calibration_region")
    for member in members:
        target = active_images[member].data
        for start, end in parsed:
            if end > len(target) or target[start:end] != canonical[start:end]:
                raise HomologyError(
                    f"{context}: {member} differs from {canonical_label} "
                    f"in declared exact range 0x{start:06x}:0x{end:06x}"
                )


def validate_families(
    images: Mapping[str, Image],
    families: Mapping[str, Mapping[str, object]],
    path: Path | str = HOMOLOGY_REGISTRY,
) -> None:
    active_images = {label: image for label, image in images.items() if image.stage == STAGE_ACTIVE}
    parked_labels = {label for label, image in images.items() if image.stage == STAGE_PARKED}
    declared: list[str] = []
    layout_ids: set[str] = set()
    for key, row in families.items():
        context = f"{path} [family.{key}]"
        if not isinstance(row, Mapping):
            raise HomologyError(f"{context}: expected a table")
        members = _validate_family_metadata(row, context, active_images, parked_labels)
        declared.extend(members)
        validate_layouts(row, context, layout_ids)
        _validate_family_ranges(row, context, members, active_images)

    if len(declared) != len(set(declared)):
        raise HomologyError(f"{path}: a ROM belongs to more than one family")
    if set(declared) != set(active_images):
        raise HomologyError(
            f"{path}: family coverage differs; "
            f"missing={sorted(set(active_images) - set(declared))}; "
            f"extra={sorted(set(declared) - set(active_images))}"
        )


def validate_parked(images: Mapping[str, Image], path: Path | str = IMAGE_REGISTRY) -> None:
    """Enforce the lightweight intake gate on every parked stock ROM."""
    parked = [images[label] for label in sorted(images) if images[label].stage == STAGE_PARKED]
    if not parked:
        return

    for image in parked:
        context = f"{path} parked {image.label}"
        if len(image.data) not in SUPPORTED_FLASH_SIZES:
            raise HomologyError(f"{context}: unsupported flash size 0x{len(image.data):x}")
        sidecar = image.path.with_name(image.path.name + ".md5")
        expected_md5 = (
            f"{hashlib.md5(image.data, usedforsecurity=False).hexdigest()} *{image.path.name}\n"
        )
        try:
            actual_md5 = sidecar.read_text(encoding="ascii")
        except OSError as error:
            raise HomologyError(f"{context}: missing MD5 sidecar {sidecar}") from error
        if actual_md5 != expected_md5:
            raise HomologyError(f"{context}: MD5 sidecar {sidecar} differs")
        calibration, _ = read_identity(image.data)
        expected_prefix = f"1{image.label}"
        if not calibration.startswith(expected_prefix):
            raise HomologyError(
                f"{context}: calibration {calibration!r} does not start with {expected_prefix!r}"
            )
        software_ids = extract_software_ids(image.data)
        if not software_ids:
            raise HomologyError(f"{context}: no software identifier found in identity blocks")
        audit = audit_checksums(image.data, software_ids)
        if not audit.valid:
            raise HomologyError(
                f"{context}: factory checksum audit failed: {', '.join(audit.failures)}"
            )


def anchor_labels(families: Mapping[str, Mapping[str, object]]) -> tuple[str, ...]:
    """Return the sorted layout-owning homology anchor ROM labels declared in homology.toml."""
    labels: set[str] = set()
    for row in families.values():
        if not row.get("homology_anchor", row.get("l0", True)):
            continue
        layouts = row.get("layouts")
        if isinstance(layouts, Mapping):
            labels.update(str(image) for image in layouts.values())
    return tuple(sorted(labels))


def validate_software_ids(
    images: Mapping[str, Image],
    families: Mapping[str, Mapping[str, object]],
    path: Path | str = HOMOLOGY_REGISTRY,
) -> None:
    """Bind every declared family identifier to a string inside a member image."""

    for key, row in families.items():
        context = f"{path} [family.{key}]"
        declared = row["software_ids"]
        members = row["members"]
        if not isinstance(declared, list) or not declared or not isinstance(members, list):
            raise HomologyError(f"{context}: software_ids must name at least one identifier")
        declared_ids = [str(value) for value in declared]
        carried = {
            str(member): {block for block in read_identity(images[str(member)].data)[1] if block}
            for member in members
        }
        unseen = sorted(
            value for value in declared_ids if not any(value in found for found in carried.values())
        )
        if unseen:
            raise HomologyError(f"{context}: no member image carries {unseen}")
        unnamed = sorted(
            member for member, found in carried.items() if not found & set(declared_ids)
        )
        if unnamed:
            raise HomologyError(f"{context}: members {unnamed} carry no declared identifier")


def validate_relationships(
    families: Mapping[str, Mapping[str, object]],
    relationships: object,
    path: Path | str = HOMOLOGY_REGISTRY,
) -> None:
    if not isinstance(relationships, list):
        raise HomologyError(f"{path}: relationship must be an array of tables")
    required = {
        "left_family",
        "right_family",
        "kind",
        "direct_address_inheritance",
        "evidence",
    }
    seen: set[tuple[str, str]] = set()
    for index, row in enumerate(relationships):
        context = f"{path} [[relationship]] #{index + 1}"
        if not isinstance(row, dict) or set(row) != required:
            actual = set(row) if isinstance(row, dict) else set()
            raise HomologyError(
                f"{context}: fields differ; missing={sorted(required - actual)}; "
                f"extra={sorted(actual - required)}"
            )
        left, right = row["left_family"], row["right_family"]
        if (
            not isinstance(left, str)
            or not isinstance(right, str)
            or left not in families
            or right not in families
            or left == right
        ):
            raise HomologyError(f"{context}: invalid family references")
        key = (left, right) if left < right else (right, left)
        if key in seen:
            raise HomologyError(f"{context}: duplicate family relationship")
        seen.add(key)
        kind = row["kind"]
        evidence = row["evidence"]
        if (
            not isinstance(kind, str)
            or not kind.strip()
            or type(row["direct_address_inheritance"]) is not bool
            or not isinstance(evidence, str)
            or not evidence.strip()
        ):
            raise HomologyError(f"{context}: invalid relationship metadata")


def build_report(
    image_registry: Path | str = IMAGE_REGISTRY,
    homology_registry: Path | str = HOMOLOGY_REGISTRY,
    *,
    homology_text: str | None = None,
) -> str:
    """Render a validated report, including a proposed registry without writing it."""
    images = load_images(image_registry, include_parked=True)
    settings, families, relationships = load_homology(homology_registry, text=homology_text)
    validate_families(images, families, homology_registry)
    validate_software_ids(images, families, homology_registry)
    validate_relationships(families, relationships, homology_registry)
    validate_parked(images, image_registry)
    return render_csv(
        measure_pairs(images, settings, anchors=anchor_labels(families), families=families)
    )


def check_report(path: Path | str, report: str) -> None:
    """Require the exact bytes rendered from the validated registry and images."""
    path = Path(path)
    try:
        current = path.read_bytes()
    except OSError as error:
        raise HomologyError(f"report not found: {path}") from error
    if current != report.encode("utf-8"):
        raise HomologyError(f"{path}: report is stale")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="output CSV path",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify that the output already matches the measured report",
    )
    args = parser.parse_args(argv)
    try:
        report = build_report()
        if args.check:
            try:
                check_report(args.output, report)
            except HomologyError as error:
                raise HomologyError(
                    f"{error}; regenerate with {Path(__file__).relative_to(ROOT)}"
                ) from error
            print(f"status=PASS report={args.output} pairs={report.count(chr(10)) - 1}")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(report, encoding="utf-8")
            print(f"status=WROTE report={args.output} pairs={report.count(chr(10)) - 1}")
    except HomologyError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
