#!/usr/bin/env python3
"""Triage candidate Hitachi SH-2E stock ROM images for intake classification.

Automates Step 2 of rom-images/new-rom-intake.md against the repository's
registered lineage anchors:
- identity extraction (calibration ID, software IDs, MCU class, HIEOLPG stamp)
- factory checksum audit and runtime_a/runtime_b field discovery
- O(N*K) exact-code and 64-byte code-window similarity against same-MCU anchors
- 32-byte interpolation-kernel relocation across modelled kernels
- DTC descriptor table probing and canonical carry count
- recommended intake branch (A/B/C/D/E)
"""

from __future__ import annotations

import argparse
from array import array
from collections import Counter
import csv
from dataclasses import asdict, dataclass
from functools import reduce
import hashlib
import json
from operator import xor
from pathlib import Path
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import rom_homology
from tools.mapkit import dtc_projection

KB_CONFIG = ROOT / "tools" / "kb" / "config.toml"

SH7058_SIZE = 0x100000
SH7059_SIZE = 0x180000
CALIBRATION_END = 0x020000
MCU_RE = re.compile(rb"SH705[0-9]{3}[A-Z]")
SWID_RE = re.compile(r"^[0-9A-Z]{6,11}$")
RETAINED_VECTOR_SUM16_IDS = frozenset({"2FZ35YN21"})

KERNEL_WINDOW_SIZE = 32
KERNEL_SPAN = 256
KERNEL_STRIDE = 2
KERNEL_MIN_WINDOWS = 16
NEAR_CODE_SYMMETRIC_THRESHOLD = 0.70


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


@dataclass(frozen=True)
class AnchorHomology:
    anchor: str
    layout: str
    exact_code: bool
    exact_boot_and_code: bool
    symmetric_ratio: float
    left_to_right_ratio: float
    right_to_left_ratio: float


@dataclass(frozen=True)
class KernelMatch:
    source_kernel: int
    fused: bool
    windows_found: int
    windows_total: int
    candidate_target: int | None


@dataclass(frozen=True)
class InterpRelocation:
    anchor: str
    layout: str
    matched_kernels: int
    total_kernels: int
    min_windows: int
    max_windows: int
    kernels: tuple[KernelMatch, ...]


@dataclass(frozen=True)
class DtcProbe:
    ok: bool
    descriptor_start: int | None
    record_count: int | None
    carried_count: int | None
    omitted_count: int | None
    error: str | None


@dataclass(frozen=True)
class TriageResult:
    path: str
    size: int
    mcu: str
    mcu_string: str | None
    sha256: str
    code_sha256: str | None
    calibration_id: str
    ecuid: str
    part_suffix: str | None
    software_ids: tuple[str, ...]
    hieolpg: str | None
    checksum: ChecksumAudit
    best_homology: AnchorHomology | None
    homologies: tuple[AnchorHomology, ...]
    best_interp: InterpRelocation | None
    interps: tuple[InterpRelocation, ...]
    dtc: DtcProbe
    branch: str
    branch_reason: str


@dataclass(frozen=True)
class AnchorEntry:
    rom: str
    layout: str
    mcu: str
    size: int
    data: bytes
    code_sha256: str
    code_windows: tuple[bytes, ...]
    code_window_set: frozenset[bytes]
    kernels: tuple[tuple[int, bool, tuple[bytes, ...], tuple[bytes, ...]], ...]


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "big")


def _sum16(data: bytes, start: int, end: int, exclusions: frozenset[int] = frozenset()) -> int:
    words = array("H")
    words.frombytes(memoryview(data)[start:end])
    if sys.byteorder != "big":
        words.byteswap()
    for off in exclusions:
        if start <= off < end and (off - start) % 2 == 0:
            words[(off - start) // 2] = 0
    return sum(words) & 0xFFFF


def _decode_hieolpg(data: bytes) -> str | None:
    if len(data) < 0x7030 or data[0x7020:0x7028] != b"HIEOLPG\x01":
        return None
    raw = data[0x7028:0x702E]
    digits = raw.hex()
    if not digits[:10].isdigit():
        return raw.hex()
    return f"20{digits[0:2]}-{digits[2:4]}-{digits[4:6]} {digits[6:8]}:{digits[8:10]}"


def _extract_software_ids(data: bytes) -> tuple[str, ...]:
    _, raw_ids = rom_homology.read_identity(data)
    found = [item for item in raw_ids if item]
    if found:
        return tuple(dict.fromkeys(found))
    fallback = []
    for off in (0x6F09, 0x7009):
        if off + 11 <= len(data):
            token = data[off : off + 11].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
            if SWID_RE.fullmatch(token):
                fallback.append(token)
    return tuple(dict.fromkeys(fallback))


def _detect_mcu(size: int) -> str:
    if size == SH7058_SIZE:
        return "SH7058"
    if size == SH7059_SIZE:
        return "SH7059"
    return "unknown"


def _find_runtime_a(data: bytes) -> tuple[str, int, int] | None:
    sz = len(data)
    if sz not in (SH7058_SIZE, SH7059_SIZE):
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
        # Excluding (x, s): calc_xor = total_xor ^ x ^ s == x  =>  s == total_xor
        # calc_sum = (total_sum - x - s) mod 2^32 == s  =>  x == (total_sum - 2*s) mod 2^32
        target_s = total_xor
        target_x = (total_sum - 2 * target_s) & 0xFFFFFFFF
        for s_off in range(0x8204, scan_end, 4):
            if _u32(data, s_off) != target_s:
                continue
            for delta in (-8, -4, 4, 8):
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


def audit_checksums(data: bytes, software_ids: tuple[str, ...]) -> ChecksumAudit:
    sz = len(data)
    if sz not in (SH7058_SIZE, SH7059_SIZE):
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


def _extract_code_windows(data: bytes, settings: rom_homology.Settings) -> tuple[bytes, ...]:
    windows = []
    wsize = settings.window_size
    for off in range(settings.code_start, len(data) - wsize + 1, settings.source_stride):
        chunk = data[off : off + wsize]
        counts = Counter(chunk)
        if (
            len(counts) < settings.min_distinct_bytes
            or counts.most_common(1)[0][1] / wsize > settings.max_dominant_fraction
        ):
            continue
        windows.append(chunk)
    return tuple(windows)


def _build_code_window_set(data: bytes, settings: rom_homology.Settings) -> frozenset[bytes]:
    mv = memoryview(data)
    wsize = settings.window_size
    return frozenset(
        bytes(mv[off : off + wsize])
        for off in range(settings.code_start, len(data) - wsize + 1, settings.target_stride)
    )


def _load_interp_kernels(
    layout_id: str,
    rom_data: bytes,
    kb_config: dict,
    root: Path = ROOT,
) -> tuple[tuple[int, bool, tuple[bytes, ...], tuple[bytes, ...]], ...]:
    census_cfg = kb_config.get("l0", {}).get("census", {}).get(layout_id)
    if not census_cfg or "interp" not in census_cfg:
        return ()
    interp_path = root / census_cfg["interp"]
    if not interp_path.is_file():
        return ()
    kernels: dict[int, bool] = {}
    with interp_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            k_addr = int(row["kernel"], 16)
            w_addr = int(row["wrapper"], 16)
            fused = w_addr == k_addr
            kernels[k_addr] = kernels.get(k_addr, False) or fused

    entries = []
    for k_addr in sorted(kernels):
        if k_addr + KERNEL_SPAN + KERNEL_WINDOW_SIZE > len(rom_data):
            continue
        windows = tuple(
            rom_data[k_addr + off : k_addr + off + KERNEL_WINDOW_SIZE]
            for off in range(0, KERNEL_SPAN, KERNEL_STRIDE)
        )
        # Pigeonhole prefilter: any 32-byte match within [0..256+32) must
        # fully cover at least one aligned 16-byte chunk in [0..256+16).
        prefilter = tuple(
            rom_data[k_addr + off : k_addr + off + 16]
            for off in range(0, KERNEL_SPAN + 16, 16)
        )
        entries.append((k_addr, kernels[k_addr], windows, prefilter))
    return tuple(entries)


def load_anchors(root: Path = ROOT) -> tuple[rom_homology.Settings, tuple[AnchorEntry, ...]]:
    images = rom_homology.load_images(root / "rom-images" / "roms.csv")
    settings, families, _ = rom_homology.load_homology(root / "rom-images" / "homology.toml")
    with (root / "tools" / "kb" / "config.toml").open("rb") as fh:
        kb_config = tomllib.load(fh)

    anchors = []
    seen_layouts = set()
    for family in families.values():
        mcu = family["mcu"]
        for layout_id, rom_label in family["layouts"].items():
            if layout_id in seen_layouts:
                continue
            seen_layouts.add(layout_id)
            img = images[rom_label]
            data = img.data
            anchors.append(
                AnchorEntry(
                    rom=rom_label,
                    layout=layout_id,
                    mcu=mcu,
                    size=len(data),
                    data=data,
                    code_sha256=hashlib.sha256(data[settings.code_start :]).hexdigest(),
                    code_windows=_extract_code_windows(data, settings),
                    code_window_set=_build_code_window_set(data, settings),
                    kernels=_load_interp_kernels(layout_id, data, kb_config, root),
                )
            )
    return settings, tuple(anchors)


def measure_interp_relocation(
    data: bytes,
    anchor: AnchorEntry,
    code_start: int = CALIBRATION_END,
) -> InterpRelocation | None:
    if not anchor.kernels:
        return None
    matches = []
    for k_addr, fused, windows, prefilter in anchor.kernels:
        if not any(data.find(chunk, code_start) != -1 for chunk in prefilter):
            matches.append(KernelMatch(k_addr, fused, 0, len(windows), None))
            continue
        base_votes: Counter[int] = Counter()
        found = 0
        for idx, win in enumerate(windows):
            win_off = idx * KERNEL_STRIDE
            pos = data.find(win, code_start)
            hit = False
            while pos != -1:
                if pos % 2 == 0:
                    hit = True
                    base_votes[pos - win_off] += 1
                    break
                pos = data.find(win, pos + 1)
            if hit:
                found += 1
        candidate = base_votes.most_common(1)[0][0] if base_votes else None
        matches.append(KernelMatch(k_addr, fused, found, len(windows), candidate))

    matched_kernels = sum(1 for m in matches if m.windows_found >= KERNEL_MIN_WINDOWS)
    counts = [m.windows_found for m in matches]
    return InterpRelocation(
        anchor=anchor.rom,
        layout=anchor.layout,
        matched_kernels=matched_kernels,
        total_kernels=len(matches),
        min_windows=min(counts),
        max_windows=max(counts),
        kernels=tuple(matches),
    )


def probe_dtc(
    data: bytes,
    source_rows: list[dict[str, str]] | None = None,
    source_data: bytes | None = None,
) -> DtcProbe:
    try:
        tables = dtc_projection.locate_tables(data)
    except dtc_projection.DtcProjectionError as error:
        return DtcProbe(False, None, None, None, None, str(error))
    try:
        rows, dropped = dtc_projection.project(
            "CANDIDATE",
            source_rows=source_rows,
            source=source_data,
            target=data,
        )
    except dtc_projection.DtcProjectionError as error:
        return DtcProbe(True, tables.start, tables.count, None, None, str(error))
    return DtcProbe(True, tables.start, tables.count, len(rows), len(dropped), None)


def classify_branch(
    mcu: str,
    checksum: ChecksumAudit,
    best_homology: AnchorHomology | None,
    best_interp: InterpRelocation | None,
    dtc: DtcProbe,
) -> tuple[str, str]:
    if mcu == "unknown":
        return "E", "unsupported flash size / MCU class"
    if not checksum.valid:
        return "E", f"checksum failure ({', '.join(checksum.failures)})"
    if not dtc.ok:
        return "E", f"DTC descriptor table not found ({dtc.error})"
    if best_homology is not None and best_homology.exact_boot_and_code:
        return "A", f"byte-identical boot and code ranges with {best_homology.anchor}"
    if best_homology is not None and best_homology.exact_code:
        return "B", f"byte-identical code above 0x20000 with {best_homology.anchor} (boot prefix differs)"
    relocates_all = (
        best_interp is not None
        and best_interp.total_kernels > 0
        and best_interp.matched_kernels == best_interp.total_kernels
    )
    if (
        best_homology is not None
        and best_homology.symmetric_ratio >= NEAR_CODE_SYMMETRIC_THRESHOLD
        and relocates_all
    ):
        return (
            "B",
            f"near-code ({best_homology.symmetric_ratio * 100:.1f}% vs {best_homology.anchor}) "
            f"with full interp relocation ({best_interp.matched_kernels}/{best_interp.total_kernels} from {best_interp.anchor})",
        )
    if relocates_all:
        return (
            "C",
            f"distinct code with full interp relocation "
            f"({best_interp.matched_kernels}/{best_interp.total_kernels}, "
            f"{best_interp.min_windows}-{best_interp.max_windows}/128 windows from {best_interp.anchor})",
        )
    if best_interp is not None and best_interp.matched_kernels > 0:
        return (
            "D",
            f"partial interp relocation ({best_interp.matched_kernels}/{best_interp.total_kernels} "
            f"from {best_interp.anchor}); independent recovery required",
        )
    return "D", "distinct code with no relocated modelled interpolation library"


def triage_image(
    path: Path,
    settings: rom_homology.Settings,
    anchors: tuple[AnchorEntry, ...],
    *,
    source_dtc_rows: list[dict[str, str]] | None = None,
    source_dtc_data: bytes | None = None,
    run_homology: bool = True,
    run_interp: bool = True,
) -> TriageResult:
    data = path.read_bytes()
    sz = len(data)
    mcu = _detect_mcu(sz)
    sha = hashlib.sha256(data).hexdigest()
    code_sha = hashlib.sha256(data[settings.code_start :]).hexdigest() if sz > settings.code_start else None

    cal_id = ""
    if sz >= rom_homology.CALIBRATION_OFFSET + rom_homology.IDENTITY_WIDTH:
        cal_id, _ = rom_homology.read_identity(data)
    ecuid = cal_id[:6] if cal_id else ""
    part_suffix = ecuid[1:6] if len(ecuid) == 6 and ecuid.startswith("1") else None
    software_ids = _extract_software_ids(data) if sz >= 0x7020 else ()
    mcu_match = MCU_RE.search(data[: min(sz, 0x8200)])
    mcu_string = mcu_match.group(0).decode("ascii") if mcu_match else None
    hieolpg = _decode_hieolpg(data)

    checksum = audit_checksums(data, software_ids)

    same_mcu_anchors = [a for a in anchors if a.size == sz]
    homologies: list[AnchorHomology] = []
    if run_homology and same_mcu_anchors and code_sha is not None:
        c_wins = _extract_code_windows(data, settings)
        c_set = _build_code_window_set(data, settings)
        for anchor in same_mcu_anchors:
            if code_sha == anchor.code_sha256:
                exact_boot = data[:0x8200] == anchor.data[:0x8200]
                homologies.append(
                    AnchorHomology(anchor.rom, anchor.layout, True, exact_boot, 1.0, 1.0, 1.0)
                )
                continue
            lr = sum(1 for w in c_wins if w in anchor.code_window_set) / len(c_wins) if c_wins else 0.0
            rl = (
                sum(1 for w in anchor.code_windows if w in c_set) / len(anchor.code_windows)
                if anchor.code_windows
                else 0.0
            )
            homologies.append(
                AnchorHomology(anchor.rom, anchor.layout, False, False, min(lr, rl), lr, rl)
            )
        homologies.sort(key=lambda h: (h.exact_boot_and_code, h.exact_code, h.symmetric_ratio), reverse=True)
    best_homology = homologies[0] if homologies else None

    interps: list[InterpRelocation] = []
    if run_interp and anchors and code_sha is not None:
        anchor_sizes = {a.layout: a.size for a in anchors}
        for anchor in anchors:
            rel = measure_interp_relocation(data, anchor, settings.code_start)
            if rel is not None:
                interps.append(rel)
        interps.sort(
            key=lambda r: (
                r.matched_kernels / r.total_kernels,
                r.min_windows,
                r.max_windows,
                anchor_sizes.get(r.layout) == sz,
            ),
            reverse=True,
        )
    best_interp = interps[0] if interps else None

    dtc = probe_dtc(data, source_rows=source_dtc_rows, source_data=source_dtc_data)
    branch, reason = classify_branch(mcu, checksum, best_homology, best_interp, dtc)

    return TriageResult(
        path=str(path),
        size=sz,
        mcu=mcu,
        mcu_string=mcu_string,
        sha256=sha,
        code_sha256=code_sha,
        calibration_id=cal_id,
        ecuid=ecuid,
        part_suffix=part_suffix,
        software_ids=software_ids,
        hieolpg=hieolpg,
        checksum=checksum,
        best_homology=best_homology,
        homologies=tuple(homologies),
        best_interp=best_interp,
        interps=tuple(interps),
        dtc=dtc,
        branch=branch,
        branch_reason=reason,
    )


def _collect_paths(inputs: list[str], glob_pattern: str, registered: bool, root: Path) -> list[Path]:
    paths: list[Path] = []
    if registered:
        images = rom_homology.load_images(root / "rom-images" / "roms.csv")
        paths.extend(images[label].path for label in sorted(images))
    for item in inputs:
        p = Path(item).expanduser()
        if p.is_file():
            paths.append(p)
        elif p.is_dir():
            paths.extend(sorted(f for f in p.rglob(glob_pattern) if f.is_file()))
        else:
            raise FileNotFoundError(f"input path not found: {item}")
    return paths


def _format_table(results: list[TriageResult]) -> str:
    lines = [
        f"{'ECUID':<7} {'SWID':<10} {'MCU':<6} {'CS':<4} {'rtA':<15} "
        f"{'Best anchor':<16} {'Interp':<18} {'DTC':<9} {'Br':<2} File"
    ]
    for r in results:
        swid = r.software_ids[-1] if r.software_ids else "-"
        cs = "OK" if r.checksum.valid else "FAIL"
        rta = (
            f"{r.checksum.runtime_a_xor_field:#x}/{r.checksum.runtime_a_sum_field:#x}"
            if r.checksum.runtime_a_xor_field is not None
            else "-"
        )
        if r.best_homology:
            hom = f"{r.best_homology.anchor}:{r.best_homology.symmetric_ratio * 100:5.1f}%"
        else:
            hom = "-"
        if r.best_interp:
            bi = r.best_interp
            interp = f"{bi.anchor}:{bi.matched_kernels}/{bi.total_kernels}({bi.min_windows}-{bi.max_windows})"
        else:
            interp = "-"
        dtc_s = f"{r.dtc.carried_count}/{r.dtc.record_count}" if r.dtc.ok and r.dtc.carried_count is not None else "FAIL"
        lines.append(
            f"{(r.ecuid or '?'):<7} {swid:<10} {r.mcu:<6} {cs:<4} {rta:<15} "
            f"{hom:<16} {interp:<18} {dtc_s:<9} {r.branch:<2} {Path(r.path).name}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="*", help="Stock .bin files or directories to scan.")
    parser.add_argument(
        "--glob",
        default="*.bin",
        help="Filename glob used when scanning directories (default: *.bin).",
    )
    parser.add_argument(
        "--registered",
        action="store_true",
        help="Include all registered stock ROMs from rom-images/roms.csv.",
    )
    parser.add_argument("--no-homology", action="store_true", help="Skip 64-byte code-window homology.")
    parser.add_argument("--no-interp", action="store_true", help="Skip 32-byte interpolation kernel search.")
    parser.add_argument("--json", dest="json_output", nargs="?", const="-", help="Write JSON report to stdout or path.")
    parser.add_argument("--detail", action="store_true", help="Print per-ROM branch rationale and checksum details.")
    args = parser.parse_args(argv)

    if not args.inputs and not args.registered:
        parser.error("provide at least one input path or pass --registered")

    paths = _collect_paths(args.inputs, args.glob, args.registered, ROOT)
    if not paths:
        print("rom_triage: no matching .bin files found", file=sys.stderr)
        return 1

    settings, anchors = load_anchors(ROOT)
    source_dtc_rows = dtc_projection.read_registry(dtc_projection.SOURCE_ROM)
    source_dtc_data = next(a.data for a in anchors if a.rom == dtc_projection.SOURCE_ROM)

    results = [
        triage_image(
            p,
            settings,
            anchors,
            source_dtc_rows=source_dtc_rows,
            source_dtc_data=source_dtc_data,
            run_homology=not args.no_homology,
            run_interp=not args.no_interp,
        )
        for p in paths
    ]

    if args.json_output is not None:
        payload = json.dumps([asdict(r) for r in results], indent=2)
        if args.json_output == "-":
            print(payload)
        else:
            Path(args.json_output).write_text(payload + "\n", encoding="utf-8")
            print(_format_table(results))
    else:
        print(_format_table(results))
        if args.detail:
            print()
            for r in results:
                print(f"[{r.ecuid or Path(r.path).name}] Branch {r.branch}: {r.branch_reason}")
                if r.hieolpg:
                    print(f"  HIEOLPG: {r.hieolpg}  MCU string: {r.mcu_string or '-'}")
                if r.checksum.runtime_b_end is not None:
                    print(f"  runtime_b: 0x2040c..{r.checksum.runtime_b_end:#x}")
                if r.checksum.vector_sum16_retained:
                    print("  note: vector_sum16 mismatch retained (known 2FZ35YN21 factory pattern)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
