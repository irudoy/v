# ROM image support: dump registry, calibration-array reads, and measurement.
# The contract is in tools/map-analysis-pipeline.md. This is a library rather
# than a script. load_maps.py uses it to characterize the layer in the same run
# that creates nodes, and show.py/ptrscan.py use it for inspection.
#
# Tool boundary: it MEASURES but does not INFER. Range, monotonicity, and contents
# are properties of image bytes and are read identically for maps of any
# semantics. Axis meaning, units, and map semantics are code conclusions supplied
# by traces through the handwritten layer (defs/registries/<rom>.findings.csv and
# <rom>.axes.csv). Inferring meaning from data shape caused two earlier
# pattern-scan errors (P6) and is intentionally absent here.
#
# Monotonicity is different: an ascending array is a kernel requirement, not a
# semantic guess. The kernel scans backward from the highest point to the first
# value <= the current input. An array that violates this rule cannot act as its
# axis regardless of its assigned name.
from __future__ import annotations

import csv
import hashlib
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

HERE = str(Path(__file__).resolve().parent)
IMAGES = str(Path(__file__).resolve().parents[4] / "rom-images")
REGISTRY = str(Path(IMAGES) / "roms.csv")

# Calibration element size in bytes. Both types are unsigned: all five 2D
# finishers read EXTU.B or EXTU.W for both interpolation operands, and there is
# no EXTS instruction in 0x26740..0x26BC4 (defs/analysis/calibration/JK08A.notes.md, "2D map element
# encoding"). A signed element must be declared here together with code that
# reads it as signed.
ELEM = {"uint8": 1, "uint16": 2}

# Erased flash: an unprogrammed cell reads as all one bits.
ERASED = {"uint8": 0xFF, "uint16": 0xFFFF}


class ScanHit(TypedDict):
    at: int
    value: int
    kind: str


class ArrayMeasure(TypedDict):
    vmin: int
    vmax: int
    values_hash: str


def addr_int(a: int | str) -> int:
    """Graph address as a hexadecimal string without 0x, or an integer."""
    return a if isinstance(a, int) else int(str(a), 16)


class Image:
    """Bytes of one dump. File offsets equal addresses because the base is 0x0."""

    def __init__(self, rom: str, path: str | Path, data: bytes) -> None:
        self.rom, self.path, self.data = rom, path, data

    def __len__(self) -> int:
        return len(self.data)

    def values(self, addr: int | str, n: int, storagetype: str) -> list[int]:
        """Read n contiguous unsigned big-endian elements."""
        if storagetype not in ELEM:
            raise ValueError(f"undeclared element {storagetype!r}; expected one of {tuple(ELEM)}")
        size, addr = ELEM[storagetype], addr_int(addr)
        end = addr + n * size
        if addr < 0 or end > len(self.data):
            raise ValueError(
                f"{self.rom}: {addr:#x} + {n} x {size} B exceeds image size {len(self.data):#x} B"
            )
        return [int.from_bytes(self.data[i : i + size], "big") for i in range(addr, end, size)]

    def table(
        self,
        addr: int | str,
        width: int,
        height: int | None,
        storagetype: str,
    ) -> list[list[int]]:
        """Read a map by rows: r5 axis (:AXIS_X) rows and r6 axis columns.

        Finisher geometry is cell = table + idxY + width*idxX. idxX indexes the
        r5 axis, and the wrapper supplies the row stride: 0x10 for 16x16 uint8
        and 8 for 8x8 through 0x26040. The row stride is the row length, so the
        number of columns equals the r6-axis length. Every JK08A 2D wrapper has
        equal axis lengths (4x4, 8x8, or 16x16), where this value also equals the
        row count. A nonsquare wrapper is still read from the formula rather than
        from that coincidence.
        """
        if height is None or height == 0:
            return [self.values(addr, width, storagetype)]
        flat = self.values(addr, width * height, storagetype)
        return [flat[i * height : (i + 1) * height] for i in range(width)]

    def scan(self, lo: int, hi: int) -> list[ScanHit]:
        """Find image words whose values fall in [lo, hi].

        Both constant forms are searched. mov.l reads a 32-bit word on a
        four-byte boundary, which is a pool pointer. mov.w reads a 16-bit word
        on a two-byte boundary and can hold calibration addresses such as 0xB33A
        and 0x8FDC. The reference linear backtrack read such constants as 32-bit
        and failed at five catalog sites, so this form is handled separately.

        When a matching 32-bit word also fits in 16 bits, its low half carries
        the same value and is not counted as a separate hit. It is one constant,
        not two.
        """
        out: list[ScanHit] = []
        halves: set[int] = set()
        for off in range(0, len(self.data) - 3, 4):
            v = int.from_bytes(self.data[off : off + 4], "big")
            if lo <= v <= hi:
                out.append({"at": off, "value": v, "kind": "mov.l"})
                if v <= 0xFFFF:
                    halves.add(off + 2)
        if lo <= 0xFFFF:
            for off in range(0, len(self.data) - 1, 2):
                v = int.from_bytes(self.data[off : off + 2], "big")
                if lo <= v <= min(hi, 0xFFFF) and off not in halves:
                    out.append({"at": off, "value": v, "kind": "mov.w"})
        return sorted(out, key=lambda r: r["at"])


def measure(values: Sequence[int]) -> ArrayMeasure:
    """Measure the range and contents directly represented by an image array.

    A hash is required where values are absent from the graph. A map can contain
    up to 256 cells; contents remain in the image and identical maps are found by
    hash. Axis values are stored in full on the node and identical axes are
    matched by list comparison, where a hash would duplicate the same fact.
    """
    return {
        "vmin": min(values),
        "vmax": max(values),
        "values_hash": hashlib.sha256(",".join(map(str, values)).encode()).hexdigest()[:16],
    }


def erased(values: Iterable[int], storagetype: str) -> bool:
    """Return whether every array bit is one, indicating erased flash.

    This is a storage-medium property rather than a semantic inference. NOR flash
    erases to one bits, so an all-0xFF declared array is absent.
    """
    return all(v == ERASED[storagetype] for v in values)


def monotone(values: Iterable[int | float]) -> bool:
    """Return whether an array is non-strictly ascending.

    The kernel scans linearly from the highest point down to the first breakpoint
    <= the current value. This works only for an ascending array. An array that
    violates the rule cannot be the axis regardless of the resolver label.
    """
    return all(a <= b for a, b in pairwise(values))


@cache
def _load_registry_cached(
    resolved: str,
    _mtime_ns: int,
    _size: int,
) -> tuple[tuple[tuple[str, str], ...], ...]:
    resolved_path = Path(resolved)
    with resolved_path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    seen: dict[str, dict[str, str]] = {}
    base = resolved_path.parent
    result: list[tuple[tuple[str, str], ...]] = []
    for raw_row in rows:
        r = {k: v for k, v in raw_row.items() if k is not None and v is not None}
        r["path"] = str(base / r["path"])
        if not r["sha256"]:
            raise ValueError(f"{resolved}: {r['path']} has no sha256; dumps are identified by it")
        if r["rom"]:
            if r["rom"] in seen:
                raise ValueError(f"{resolved}: label {r['rom']} is assigned to two images")
            seen[r["rom"]] = r
        result.append(tuple(r.items()))
    return tuple(result)


def registry(path: str | Path = REGISTRY) -> list[dict[str, str]]:
    """Read the image registry: one dump per row and its optional graph ROM label.

    The registry is machine-readable. Human identification, provenance, part
    number, and confidence are in rom-images/README.md. SHA-256 is declared here
    because dump identification is a run precondition rather than human-only
    reference data.
    """
    registry_path = Path(path)
    if not registry_path.exists():
        raise ValueError(f"image registry not found: {path}")
    resolved = registry_path.resolve()
    st = resolved.stat()
    return [
        dict(items) for items in _load_registry_cached(str(resolved), st.st_mtime_ns, st.st_size)
    ]


@cache
def _read_verified_image(resolved: str, _mtime_ns: int, _size: int, expected_sha256: str) -> bytes:
    data = Path(resolved).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if got != expected_sha256:
        raise ValueError(
            f"{resolved}: sha256 is {got}, registry declares "
            f"{expected_sha256}; this is a different dump"
        )
    return data


def load(rom: str, path: str | Path = REGISTRY) -> Image:
    """Load an image by graph label and verify it by SHA-256.

    Verification is substantive: the census comes from a Ghidra project built
    from one file, while measurement performs a separate disk read. Substitution
    would otherwise yield 227 axes of plausible numbers from the wrong dump,
    indistinguishable from facts in the graph.
    """
    row = next((r for r in registry(path) if r["rom"] == rom), None)
    if row is None:
        raise ValueError(f"{path}: no image with label {rom} in registry")
    image_path = Path(row["path"])
    if not image_path.exists():
        raise ValueError(f"{row['path']}: file not found although registry declares image {rom}")
    resolved = image_path.resolve()
    st = resolved.stat()
    data = _read_verified_image(str(resolved), st.st_mtime_ns, st.st_size, row["sha256"])
    return Image(rom, row["path"], data)


def has_valid_boot_header_flags(rom: bytes | bytearray) -> bool:
    """Return True iff low-ROM ``0x0000261C`` boot flags at ``0x8000``/``0x8080`` pass."""
    if len(rom) <= 0x8080:
        return False
    r6 = rom[0x8000] & (rom[0x8080] | 0xF0)
    return r6 != 0xFF and r6 >= 0xF0
