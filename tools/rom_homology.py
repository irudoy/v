#!/usr/bin/env python3
"""Measure exact and address-independent similarity across stock flash ROMs."""

from __future__ import annotations

import argparse
from array import array
from collections import Counter
import csv
from dataclasses import dataclass
from functools import reduce
import hashlib
import io
from operator import xor
from pathlib import Path
import re
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[1]
ROM_DIR = ROOT / "rom-images"
IMAGE_REGISTRY = ROM_DIR / "roms.csv"
HOMOLOGY_REGISTRY = ROM_DIR / "homology.toml"
DEFAULT_OUTPUT = ROM_DIR / "homology.csv"
RANGE_RE = re.compile(r"0x([0-9a-fA-F]+):0x([0-9a-fA-F]+)")
LAYOUT_RE = re.compile(r"[0-9a-z]{2,8}")
STAGE_ACTIVE = "active"
STAGE_PARKED = "parked"
STAGES = frozenset({STAGE_ACTIVE, STAGE_PARKED})
SH7058_SIZE = 0x100000
SH7059_SIZE = 0x180000
CALIBRATION_END = 0x020000
SUPPORTED_FLASH_SIZES = frozenset({SH7058_SIZE, SH7059_SIZE})
SWID_RE = re.compile(r"^[0-9A-Z]{6,11}$")
RETAINED_VECTOR_SUM16_IDS = frozenset({"2FZ35YN21"})

# The identity blocks hold an eleven-byte software string nine bytes in.
# The header uses either a legacy marker or a part suffix and four tag bytes.
CALIBRATION_OFFSET = 0x008204
IDENTITY_WIDTH = 11
IDENTITY_BLOCKS = ((0x006F00, b"12345", 0x006F09), (0x007000, b"000000", 0x007009))
PART_IDENTITY_HEADER = re.compile(rb"1[A-Z0-9]{4}\x01A\x06\x04")


class HomologyError(ValueError):
    """Raised when ROM evidence or a homology declaration is inconsistent."""


@dataclass(frozen=True)
class Settings:
    code_start: int
    window_size: int
    source_stride: int
    target_stride: int
    page_size: int
    min_distinct_bytes: int
    max_dominant_fraction: float


@dataclass(frozen=True)
class Image:
    label: str
    path: Path
    registry_path: str
    sha256: str
    data: bytes
    stage: str = STAGE_ACTIVE


@dataclass(frozen=True)
class PairMetrics:
    left: str
    right: str
    left_size: int
    right_size: int
    compared_bytes: int
    same_offset_bytes: int
    differing_bytes: int
    differing_runs: int
    first_diff: int | None
    last_diff: int | None
    tail_bytes: int
    exact_pages: int
    compared_pages: int
    left_code_windows: int
    left_windows_found_in_right: int
    right_code_windows: int
    right_windows_found_in_left: int


CSV_FIELDS = (
    "left",
    "right",
    "left_size",
    "right_size",
    "compared_bytes",
    "same_offset_bytes",
    "same_offset_ratio",
    "differing_bytes",
    "differing_runs",
    "first_diff",
    "last_diff",
    "tail_bytes",
    "exact_pages",
    "compared_pages",
    "exact_page_ratio",
    "left_code_windows",
    "left_windows_found_in_right",
    "left_to_right_window_ratio",
    "right_code_windows",
    "right_windows_found_in_left",
    "right_to_left_window_ratio",
    "symmetric_window_ratio",
)


def _rom_label(registry_path: str) -> str:
    name = Path(registry_path).name
    if not name.endswith("-stock.bin"):
        raise HomologyError(f"{registry_path}: not a stock flash image")
    token = name.split("-", 1)[0]
    if not token.startswith("1") or len(token) == 1:
        raise HomologyError(f"{registry_path}: cannot derive the ROM label")
    return token[1:]


def _row_stage(row: dict[str, str], has_stage: bool, path: Path) -> str:
    if not has_stage:
        return STAGE_ACTIVE
    stage = (row.get("stage") or "").strip()
    if stage not in STAGES:
        raise HomologyError(
            f"{path}: {row.get('path', '')}: invalid stage {stage!r}; expected one of {sorted(STAGES)}"
        )
    return stage


def load_images(
    path: Path = IMAGE_REGISTRY, *, include_parked: bool = False
) -> dict[str, Image]:
    path = Path(path)
    try:
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            fieldnames = tuple(reader.fieldnames or ())
            rows = list(reader)
    except OSError as error:
        raise HomologyError(f"image registry not found: {path}") from error

    has_stage = "stage" in fieldnames
    images = {}
    seen_labels = set()
    for row in rows:
        registry_path = row.get("path", "")
        if not registry_path.endswith("-stock.bin"):
            if has_stage and (row.get("stage") or "").strip():
                raise HomologyError(
                    f"{path}: {registry_path}: non-flash entry must leave stage empty"
                )
            continue
        label = _rom_label(registry_path)
        declared_rom = (row.get("rom") or "").strip()
        if declared_rom and declared_rom != label:
            raise HomologyError(
                f"{path}: {registry_path}: rom={declared_rom!r} differs from filename label {label!r}"
            )
        if label in seen_labels:
            raise HomologyError(f"{path}: duplicate stock ROM label {label}")
        seen_labels.add(label)
        stage = _row_stage(row, has_stage, path)
        if stage == STAGE_PARKED and not include_parked:
            continue
        image_path = path.parent / registry_path
        try:
            data = image_path.read_bytes()
        except OSError as error:
            raise HomologyError(f"stock ROM not found: {image_path}") from error
        actual = hashlib.sha256(data).hexdigest()
        expected = row.get("sha256", "")
        if actual != expected:
            raise HomologyError(
                f"{image_path}: SHA-256 is {actual}, expected {expected}"
            )
        images[label] = Image(
            label=label,
            path=image_path,
            registry_path=registry_path,
            sha256=actual,
            data=data,
            stage=stage,
        )
    if not images:
        raise HomologyError(f"{path}: no stock flash images")
    return images


def load_homology(path: Path = HOMOLOGY_REGISTRY, *, text: str | None = None):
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
    settings = Settings(**raw)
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
    families = document.get("family")
    if not isinstance(families, dict) or not families:
        raise HomologyError(f"{path}: no [family.*] declarations")
    return settings, families, document.get("relationship", [])


def _parse_range(value: str, context: str) -> tuple[int, int]:
    match = RANGE_RE.fullmatch(value)
    if not match:
        raise HomologyError(f"{context}: invalid range {value!r}")
    start, end = (int(item, 16) for item in match.groups())
    if start >= end:
        raise HomologyError(f"{context}: empty range {value}")
    return start, end


def validate_layouts(row, context, seen):
    """Hold the layouts of a family to its members and its inheritance.

    A family that inherits addresses has one layout whose L0 image is the
    canonical member; every other family has one layout per member.
    """
    layouts = row["layouts"]
    if not isinstance(layouts, dict) or not layouts:
        raise HomologyError(f"{context}: layouts must be a nonempty inline table")
    for layout, image in layouts.items():
        if not LAYOUT_RE.fullmatch(layout):
            raise HomologyError(f"{context}: invalid layout id {layout!r}")
        if layout in seen:
            raise HomologyError(f"{context}: layout {layout} is declared twice")
        seen.add(layout)
        if image not in row["members"]:
            raise HomologyError(f"{context}: layout {layout} image {image} is not a member")
    images = list(layouts.values())
    if row["same_address_inheritance"]:
        if images != [row["canonical"]]:
            raise HomologyError(
                f"{context}: an inheriting family has one layout of its canonical ROM"
            )
    elif sorted(images) != sorted(row["members"]):
        raise HomologyError(f"{context}: every member needs its own layout")


def validate_families(images, families, path: Path = HOMOLOGY_REGISTRY):
    active_images = {
        label: image for label, image in images.items() if image.stage == STAGE_ACTIVE
    }
    parked_labels = {
        label for label, image in images.items() if image.stage == STAGE_PARKED
    }
    declared = []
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
    layout_ids = set()
    for key, row in families.items():
        context = f"{path} [family.{key}]"
        if not isinstance(row, dict):
            raise HomologyError(f"{context}: expected a table")
        unknown = set(row) - required - optional
        missing = required - set(row)
        if missing or unknown:
            raise HomologyError(
                f"{context}: fields differ; missing={sorted(missing)}; "
                f"extra={sorted(unknown)}"
            )
        if "l0" in row and type(row["l0"]) is not bool:
            raise HomologyError(f"{context}: l0 must be a boolean")
        if "homology_anchor" in row and type(row["homology_anchor"]) is not bool:
            raise HomologyError(f"{context}: homology_anchor must be a boolean")
        if row["kind"] not in allowed_kinds:
            raise HomologyError(f"{context}: unsupported kind {row['kind']!r}")
        members = row["members"]
        if not isinstance(members, list) or not members or len(set(members)) != len(members):
            raise HomologyError(f"{context}: members must be a unique nonempty array")
        parked_members = sorted(set(members) & parked_labels)
        if parked_members:
            raise HomologyError(
                f"{context}: parked ROMs cannot belong to a family {parked_members}"
            )
        missing_images = sorted(set(members) - set(active_images))
        if missing_images:
            raise HomologyError(f"{context}: unknown members {missing_images}")
        if row["canonical"] not in members:
            raise HomologyError(f"{context}: canonical ROM is not a member")
        if (
            not isinstance(row["mcu"], str)
            or not row["mcu"].strip()
            or type(row["flash_size"]) is not int
            or not isinstance(row["software_ids"], list)
            or any(
                not isinstance(item, str) or not item.strip()
                for item in row["software_ids"]
            )
            or type(row["same_address_inheritance"]) is not bool
            or not isinstance(row["evidence"], str)
            or not row["evidence"].strip()
        ):
            raise HomologyError(f"{context}: invalid family metadata")
        if any(len(active_images[item].data) != row["flash_size"] for item in members):
            raise HomologyError(f"{context}: member size differs from flash_size")
        declared.extend(members)
        validate_layouts(row, context, layout_ids)

        exact_ranges = row.get("exact_ranges", [])
        calibration_region = row.get("calibration_region")
        if row["kind"] == "exact-code":
            if not exact_ranges or not calibration_region:
                raise HomologyError(
                    f"{context}: exact-code families require exact_ranges and "
                    "calibration_region"
                )
            canonical = active_images[row["canonical"]].data
            parsed = [
                _parse_range(value, f"{context}.exact_ranges")
                for value in exact_ranges
            ]
            if parsed != sorted(parsed) or any(
                left[1] > right[0] for left, right in zip(parsed, parsed[1:])
            ):
                raise HomologyError(f"{context}: exact_ranges overlap or are unordered")
            _parse_range(calibration_region, f"{context}.calibration_region")
            for member in members:
                target = active_images[member].data
                for start, end in parsed:
                    if end > len(target) or target[start:end] != canonical[start:end]:
                        raise HomologyError(
                            f"{context}: {member} differs from {row['canonical']} "
                            f"in declared exact range 0x{start:06x}:0x{end:06x}"
                        )
        elif exact_ranges or calibration_region:
            raise HomologyError(
                f"{context}: only exact-code families may declare exact ranges"
            )

    if len(declared) != len(set(declared)):
        raise HomologyError(f"{path}: a ROM belongs to more than one family")
    if set(declared) != set(active_images):
        raise HomologyError(
            f"{path}: family coverage differs; "
            f"missing={sorted(set(active_images) - set(declared))}; "
            f"extra={sorted(set(declared) - set(active_images))}"
        )


@dataclass(frozen=True)
class ChecksumAudit:
    sum16_a_ok: bool
    sum16_b_ok: bool
    boot_sum16_ok: bool | None
    vector_sum16_ok: bool | None
    vector_sum16_retained: bool
    runtime_a_variant: str | None
    runtime_a_xor_field: int | None
    runtime_a_sum_field: int | None
    runtime_b_end: int | None
    valid: bool
    failures: tuple[str, ...]


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "big")


def _sum16(
    data: bytes,
    start: int,
    end: int,
    exclusions: frozenset[int] = frozenset(),
) -> int:
    words = array("H")
    words.frombytes(memoryview(data)[start:end])
    if sys.byteorder != "big":
        words.byteswap()
    for off in exclusions:
        if start <= off < end and (off - start) % 2 == 0:
            words[(off - start) // 2] = 0
    return sum(words) & 0xFFFF


def _find_runtime_a(data: bytes) -> tuple[str, int, int] | None:
    sz = len(data)
    if sz not in SUPPORTED_FLASH_SIZES:
        return None
    variants = (
        ("sh7058", 0x8204, (0x20000,)),
        ("sh7059", 0x8200, (0x8200, 0x20000)),
    )
    preferred = variants if sz == SH7058_SIZE else (variants[1], variants[0])
    scan_end = min(sz, 0x10000)
    for tag, start, base_excl in preferred:
        words = array("I")
        words.frombytes(memoryview(data)[start:sz])
        if sys.byteorder != "big":
            words.byteswap()
        for off in base_excl:
            if start <= off < sz and (off - start) % 4 == 0:
                words[(off - start) // 4] = 0
        total_xor = reduce(xor, words, 0)
        total_sum = sum(words) & 0xFFFFFFFF
        target_s = total_xor
        target_x = (total_sum - 2 * target_s) & 0xFFFFFFFF
        for s_off in range(0x8204, scan_end, 4):
            if _u32(data, s_off) != target_s:
                continue
            for delta in (-16, -12, -8, -4, 4, 8, 12, 16):
                x_off = s_off + delta
                if 0x8204 <= x_off < scan_end and _u32(data, x_off) == target_x:
                    return tag, x_off, s_off
    return None


def _find_runtime_b_end(data: bytes) -> int | None:
    if len(data) != SH7058_SIZE:
        return None
    stored_sum = _u32(data, 0x20404)
    stored_xor = _u32(data, 0x20408)
    acc_sum = 0
    acc_xor = 0
    for off in range(0x2040C, 0x24000, 4):
        word = _u32(data, off)
        acc_sum = (acc_sum + word) & 0xFFFFFFFF
        acc_xor ^= word
        if acc_sum == stored_sum and acc_xor == stored_xor:
            return off + 4
    return None


def extract_software_ids(data: bytes) -> tuple[str, ...]:
    """Return software identifiers from identity blocks, falling back to fixed offsets."""
    _, raw_ids = read_identity(data)
    found = [item for item in raw_ids if item]
    if found:
        return tuple(dict.fromkeys(found))
    fallback = []
    for off in (0x6F09, 0x7009):
        if off + 11 <= len(data):
            token = (
                data[off : off + 11]
                .split(b"\x00", 1)[0]
                .decode("ascii", errors="ignore")
                .strip()
            )
            if SWID_RE.fullmatch(token):
                fallback.append(token)
    return tuple(dict.fromkeys(fallback))


def audit_checksums(data: bytes, software_ids: tuple[str, ...]) -> ChecksumAudit:
    """Verify factory SUM16 and runtime XOR/SUM domains of an SH7058/SH7059 image."""
    sz = len(data)
    if sz not in SUPPORTED_FLASH_SIZES:
        return ChecksumAudit(
            sum16_a_ok=False,
            sum16_b_ok=False,
            boot_sum16_ok=None,
            vector_sum16_ok=None,
            vector_sum16_retained=False,
            runtime_a_variant=None,
            runtime_a_xor_field=None,
            runtime_a_sum_field=None,
            runtime_b_end=None,
            valid=False,
            failures=("unsupported_flash_size",),
        )

    s16_a = _sum16(data, 0x8202, CALIBRATION_END) == _u16(data, 0x8200)
    s16_b = _sum16(data, CALIBRATION_END + 2, sz) == _u16(data, CALIBRATION_END)
    boot_ok = None
    vec_ok = None
    vec_retained = False
    if sz == SH7059_SIZE:
        boot_ok = _sum16(data, 0x0000, 0x5FFE) == _u16(data, 0x5FFE)
        vec_ok = _sum16(data, 0x6000, 0x8200, frozenset({0x6EFE})) == _u16(data, 0x6EFE)
        if not vec_ok and any(sid in RETAINED_VECTOR_SUM16_IDS for sid in software_ids):
            vec_retained = True

    rt_a = _find_runtime_a(data)
    rt_b_end = _find_runtime_b_end(data) if sz == SH7058_SIZE else None

    failures = []
    if not s16_a:
        failures.append("sum16_a")
    if not s16_b:
        failures.append("sum16_b")
    if boot_ok is False:
        failures.append("boot_sum16")
    if vec_ok is False and not vec_retained:
        failures.append("vector_sum16")
    if rt_a is None:
        failures.append("runtime_a")
    if sz == SH7058_SIZE and rt_b_end is None:
        failures.append("runtime_b")

    return ChecksumAudit(
        sum16_a_ok=s16_a,
        sum16_b_ok=s16_b,
        boot_sum16_ok=boot_ok,
        vector_sum16_ok=vec_ok,
        vector_sum16_retained=vec_retained,
        runtime_a_variant=rt_a[0] if rt_a else None,
        runtime_a_xor_field=rt_a[1] if rt_a else None,
        runtime_a_sum_field=rt_a[2] if rt_a else None,
        runtime_b_end=rt_b_end,
        valid=not failures,
        failures=tuple(failures),
    )


def validate_parked(images: dict[str, Image], path: Path = IMAGE_REGISTRY):
    """Enforce the lightweight intake gate on every parked stock ROM."""
    parked = [
        images[label]
        for label in sorted(images)
        if images[label].stage == STAGE_PARKED
    ]
    if not parked:
        return

    for image in parked:
        context = f"{path} parked {image.label}"
        if len(image.data) not in SUPPORTED_FLASH_SIZES:
            raise HomologyError(
                f"{context}: unsupported flash size 0x{len(image.data):x}"
            )
        sidecar = image.path.with_name(image.path.name + ".md5")
        expected_md5 = (
            f"{hashlib.md5(image.data).hexdigest()} *{image.path.name}\n"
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


def anchor_labels(families: dict) -> tuple[str, ...]:
    """Return the sorted layout-owning homology anchor ROM labels declared in homology.toml."""
    return tuple(
        sorted(
            {
                image
                for row in families.values()
                if row.get("homology_anchor", row.get("l0", True))
                for image in row["layouts"].values()
            }
        )
    )


def read_identity(data: bytes) -> tuple[str, tuple[str, ...]]:
    """Return the calibration string and the software string of each block."""

    calibration = data[
        CALIBRATION_OFFSET : CALIBRATION_OFFSET + IDENTITY_WIDTH
    ].decode("ascii", "replace")
    blocks = []
    for marker_offset, marker, offset in IDENTITY_BLOCKS:
        header = data[marker_offset:offset]
        if not header.startswith(marker) and not PART_IDENTITY_HEADER.fullmatch(header):
            blocks.append("")
            continue
        field = data[offset : offset + IDENTITY_WIDTH].split(b"\x00", 1)[0]
        blocks.append(field.decode("ascii", "replace").strip())
    return calibration.strip(), tuple(blocks)


def validate_software_ids(images, families, path: Path = HOMOLOGY_REGISTRY):
    """Bind every declared family identifier to a string inside a member image."""

    for key, row in families.items():
        context = f"{path} [family.{key}]"
        declared = row["software_ids"]
        if not declared:
            raise HomologyError(
                f"{context}: software_ids must name at least one identifier"
            )
        carried = {
            member: {block for block in read_identity(images[member].data)[1] if block}
            for member in row["members"]
        }
        unseen = sorted(
            value
            for value in declared
            if not any(value in found for found in carried.values())
        )
        if unseen:
            raise HomologyError(f"{context}: no member image carries {unseen}")
        unnamed = sorted(
            member for member, found in carried.items() if not found & set(declared)
        )
        if unnamed:
            raise HomologyError(
                f"{context}: members {unnamed} carry no declared identifier"
            )


def validate_relationships(families, relationships, path: Path = HOMOLOGY_REGISTRY):
    if not isinstance(relationships, list):
        raise HomologyError(f"{path}: relationship must be an array of tables")
    required = {
        "left_family",
        "right_family",
        "kind",
        "direct_address_inheritance",
        "evidence",
    }
    seen = set()
    for index, row in enumerate(relationships):
        context = f"{path} [[relationship]] #{index + 1}"
        if not isinstance(row, dict) or set(row) != required:
            actual = set(row) if isinstance(row, dict) else set()
            raise HomologyError(
                f"{context}: fields differ; missing={sorted(required - actual)}; "
                f"extra={sorted(actual - required)}"
            )
        left, right = row["left_family"], row["right_family"]
        if left not in families or right not in families or left == right:
            raise HomologyError(f"{context}: invalid family references")
        key = tuple(sorted((left, right)))
        if key in seen:
            raise HomologyError(f"{context}: duplicate family relationship")
        seen.add(key)
        if (
            not isinstance(row["kind"], str)
            or not row["kind"].strip()
            or type(row["direct_address_inheritance"]) is not bool
            or not isinstance(row["evidence"], str)
            or not row["evidence"].strip()
        ):
            raise HomologyError(f"{context}: invalid relationship metadata")


def _meaningful(block: bytes, settings: Settings) -> bool:
    counts = Counter(block)
    return (
        len(counts) >= settings.min_distinct_bytes
        and max(counts.values()) / len(block) < settings.max_dominant_fraction
    )


def source_windows(data: bytes, settings: Settings) -> tuple[bytes, ...]:
    width = settings.window_size
    return tuple(
        block
        for start in range(
            settings.code_start,
            len(data) - width + 1,
            settings.source_stride,
        )
        if _meaningful((block := data[start : start + width]), settings)
    )


def target_window_index(data: bytes, settings: Settings) -> set[bytes]:
    width = settings.window_size
    return {
        data[start : start + width]
        for start in range(
            settings.code_start,
            len(data) - width + 1,
            settings.target_stride,
        )
    }


def _offset_metrics(left: bytes, right: bytes, page_size: int):
    compared = min(len(left), len(right))
    pages = compared // page_size
    same = 0
    differing = 0
    runs = 0
    first = None
    last = None
    previous_diff = -2
    exact_pages = 0

    for start in range(0, pages * page_size, page_size):
        end = start + page_size
        left_slice = left[start:end]
        right_slice = right[start:end]
        if left_slice == right_slice:
            same += page_size
            exact_pages += 1
            continue
        for offset, (left_byte, right_byte) in enumerate(
            zip(left_slice, right_slice), start
        ):
            if left_byte == right_byte:
                same += 1
                continue
            differing += 1
            if offset != previous_diff + 1:
                runs += 1
            if first is None:
                first = offset
            last = offset
            previous_diff = offset

    tail_start = pages * page_size
    if tail_start < compared:
        for offset, (left_byte, right_byte) in enumerate(
            zip(left[tail_start:compared], right[tail_start:compared]),
            tail_start,
        ):
            if left_byte == right_byte:
                same += 1
                continue
            differing += 1
            if offset != previous_diff + 1:
                runs += 1
            if first is None:
                first = offset
            last = offset
            previous_diff = offset

    return compared, same, differing, runs, first, last, pages, exact_pages


def select_pairs(
    images: dict[str, Image],
    anchors: tuple[str, ...] | list[str] | set[str] | None = None,
    *,
    families: dict | None = None,
) -> list[tuple[str, str]]:
    """Select deterministic comparison pairs: O(K^2) anchor pairs plus O(N*K) same-size anchor pairs."""
    labels = sorted(images)
    if anchors is None:
        return [
            (left, right)
            for idx, left in enumerate(labels)
            for right in labels[idx + 1 :]
        ]
    anchor_list = sorted(set(anchors) & set(images))
    anchor_set = set(anchor_list)
    exact_canonical: dict[str, str] = {}
    for row in (families or {}).values():
        if row.get("kind") == "exact-code" and row.get("same_address_inheritance"):
            canonical = row.get("canonical")
            for member in row.get("members", ()):
                if member != canonical:
                    exact_canonical[member] = canonical
    pairs: set[tuple[str, str]] = set()
    for idx, left in enumerate(anchor_list):
        for right in anchor_list[idx + 1 :]:
            pairs.add((left, right))
    for label in labels:
        if label in anchor_set:
            continue
        canonical = exact_canonical.get(label)
        if canonical is not None and canonical in images:
            pair = (label, canonical) if label < canonical else (canonical, label)
            pairs.add(pair)
            continue
        size = len(images[label].data)
        for anchor in anchor_list:
            if len(images[anchor].data) == size:
                pair = (label, anchor) if label < anchor else (anchor, label)
                pairs.add(pair)
    return sorted(pairs)


def measure_pairs(
    images: dict[str, Image],
    settings: Settings,
    *,
    anchors: tuple[str, ...] | list[str] | set[str] | None = None,
    families: dict | None = None,
) -> list[PairMetrics]:
    pairs = select_pairs(images, anchors=anchors, families=families)
    partners: dict[str, set[str]] = {}
    for left_label, right_label in pairs:
        partners.setdefault(left_label, set()).add(right_label)
        partners.setdefault(right_label, set()).add(left_label)

    involved = sorted(partners)
    source = {
        label: source_windows(images[label].data, settings)
        for label in involved
    }
    directional = {}
    for target_label in involved:
        index = target_window_index(images[target_label].data, settings)
        for source_label in sorted(partners[target_label]):
            directional[source_label, target_label] = sum(
                block in index for block in source[source_label]
            )

    rows = []
    for left_label, right_label in pairs:
        left = images[left_label].data
        right = images[right_label].data
        (
            compared,
            same,
            differing,
            runs,
            first,
            last,
            pages,
            exact_pages,
        ) = _offset_metrics(left, right, settings.page_size)
        rows.append(
            PairMetrics(
                left=left_label,
                right=right_label,
                left_size=len(left),
                right_size=len(right),
                compared_bytes=compared,
                same_offset_bytes=same,
                differing_bytes=differing,
                differing_runs=runs,
                first_diff=first,
                last_diff=last,
                tail_bytes=abs(len(left) - len(right)),
                exact_pages=exact_pages,
                compared_pages=pages,
                left_code_windows=len(source[left_label]),
                left_windows_found_in_right=directional[left_label, right_label],
                right_code_windows=len(source[right_label]),
                right_windows_found_in_left=directional[right_label, left_label],
            )
        )
    return rows


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def _hex_or_empty(value: int | None) -> str:
    return "" if value is None else f"0x{value:06x}"


def render_csv(rows: list[PairMetrics]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        left_ratio = _ratio(
            row.left_windows_found_in_right, row.left_code_windows
        )
        right_ratio = _ratio(
            row.right_windows_found_in_left, row.right_code_windows
        )
        writer.writerow(
            {
                "left": row.left,
                "right": row.right,
                "left_size": row.left_size,
                "right_size": row.right_size,
                "compared_bytes": row.compared_bytes,
                "same_offset_bytes": row.same_offset_bytes,
                "same_offset_ratio": f"{_ratio(row.same_offset_bytes, row.compared_bytes):.6f}",
                "differing_bytes": row.differing_bytes,
                "differing_runs": row.differing_runs,
                "first_diff": _hex_or_empty(row.first_diff),
                "last_diff": _hex_or_empty(row.last_diff),
                "tail_bytes": row.tail_bytes,
                "exact_pages": row.exact_pages,
                "compared_pages": row.compared_pages,
                "exact_page_ratio": f"{_ratio(row.exact_pages, row.compared_pages):.6f}",
                "left_code_windows": row.left_code_windows,
                "left_windows_found_in_right": row.left_windows_found_in_right,
                "left_to_right_window_ratio": f"{left_ratio:.6f}",
                "right_code_windows": row.right_code_windows,
                "right_windows_found_in_left": row.right_windows_found_in_left,
                "right_to_left_window_ratio": f"{right_ratio:.6f}",
                "symmetric_window_ratio": f"{min(left_ratio, right_ratio):.6f}",
            }
        )
    return output.getvalue()


def build_report(image_registry=IMAGE_REGISTRY, homology_registry=HOMOLOGY_REGISTRY, *,
                 homology_text=None):
    """Render a validated report, including a proposed registry without writing it."""
    images = load_images(image_registry, include_parked=True)
    settings, families, relationships = load_homology(homology_registry, text=homology_text)
    validate_families(images, families, homology_registry)
    validate_software_ids(images, families, homology_registry)
    validate_relationships(families, relationships, homology_registry)
    validate_parked(images, image_registry)
    return render_csv(
        measure_pairs(
            images, settings, anchors=anchor_labels(families), families=families
        )
    )


def check_report(path, report):
    """Require the exact bytes rendered from the validated registry and images."""
    path = Path(path)
    try:
        current = path.read_bytes()
    except OSError as error:
        raise HomologyError(f"report not found: {path}") from error
    if current != report.encode("utf-8"):
        raise HomologyError(f"{path}: report is stale")


def main(argv=None):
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
                raise HomologyError(f"{error}; regenerate with "
                                    f"{Path(__file__).relative_to(ROOT)}") from error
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
