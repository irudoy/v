"""Reject allocated or loadable ELF32 SH storage intersecting test RAM."""

import struct
from collections.abc import Iterable
from pathlib import Path


class ELFStorageError(ValueError):
    pass


def _parse_elf_header(data: bytes) -> tuple[int, int, int, int, int, int]:
    if len(data) < 52 or data[:7] != b"\x7fELF\x01\x02\x01":
        raise ELFStorageError("expected big-endian ELF32")
    header = struct.unpack_from(">HHIIIIIHHHHHH", data, 16)
    (
        elf_type,
        machine,
        version,
        _entry,
        phoff,
        shoff,
        _flags,
        ehsize,
        phsize,
        phnum,
        shsize,
        shnum,
        shstr,
    ) = header
    if machine != 42 or version != 1 or elf_type != 2 or ehsize != 52:
        raise ELFStorageError("expected executable SH ELF32 header")
    if not phnum or not shnum or phnum == 65535 or shstr == 65535:
        raise ELFStorageError("ordinary nonempty program and section tables required")
    if phsize != 32 or shsize != 40 or phoff < 52 or shoff < 52:
        raise ELFStorageError("invalid ELF table geometry")
    if phoff + phnum * phsize > len(data) or shoff + shnum * shsize > len(data):
        raise ELFStorageError("truncated ELF table")
    return phoff, phsize, phnum, shoff, shsize, shnum


def _validate_ram_ranges(
    ram_ranges: Iterable[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    ranges = tuple(ram_ranges)
    if not ranges:
        raise ELFStorageError("declared RAM required")
    for begin, size in ranges:
        if (
            type(begin) is not int
            or type(size) is not int
            or begin < 0
            or size <= 0
            or begin + size > 1 << 32
        ):
            raise ELFStorageError("invalid declared RAM extent")
    return ranges


def _require_disjoint(
    ranges: tuple[tuple[int, int], ...],
    kind: str,
    index: int,
    begin: int,
    size: int,
) -> None:
    if begin + size > 1 << 32:
        raise ELFStorageError(f"{kind}[{index}] wraps the address space")
    for ram, size_ram in ranges:
        if size and begin < ram + size_ram and ram < begin + size:
            raise ELFStorageError(
                f"{kind}[{index}] {begin:#010x}..{begin + size:#010x} "
                f"intersects declared RAM {ram:#010x}..{ram + size_ram:#010x}"
            )


def _check_load_segments(
    data: bytes,
    phoff: int,
    phsize: int,
    phnum: int,
    ranges: tuple[tuple[int, int], ...],
) -> int:
    loads = 0
    for index in range(phnum):
        kind, offset, virtual, physical, file_size, memory_size, _permissions, _alignment = (
            struct.unpack_from(">IIIIIIII", data, phoff + index * phsize)
        )
        if kind != 1:
            continue
        loads += 1
        if file_size > memory_size or offset + file_size > len(data):
            raise ELFStorageError(f"LOAD[{index}] invalid file or memory extent")
        _require_disjoint(ranges, "LOAD virtual", index, virtual, memory_size)
        _require_disjoint(ranges, "LOAD physical", index, physical, memory_size)
    return loads


def _check_alloc_sections(
    data: bytes,
    shoff: int,
    shsize: int,
    shnum: int,
    ranges: tuple[tuple[int, int], ...],
) -> int:
    allocated = 0
    for index in range(shnum):
        _name, kind, permissions, address, offset, size, _link, _info, _alignment, _entry_size = (
            struct.unpack_from(">IIIIIIIIII", data, shoff + index * shsize)
        )
        if not permissions & 2:
            continue
        allocated += 1
        if kind != 8 and offset + size > len(data):
            raise ELFStorageError(f"ALLOC[{index}] truncated contents")
        _require_disjoint(ranges, "ALLOC", index, address, size)
    return allocated


def require_separate_storage(
    path: Path | str,
    ram_ranges: Iterable[tuple[int, int]],
) -> dict[str, int]:
    """Check both ELF sections and LOAD memory extents before simulator entry."""
    data = Path(path).read_bytes()
    phoff, phsize, phnum, shoff, shsize, shnum = _parse_elf_header(data)
    ranges = _validate_ram_ranges(ram_ranges)
    loads = _check_load_segments(data, phoff, phsize, phnum, ranges)
    allocated = _check_alloc_sections(data, shoff, shsize, shnum, ranges)
    if not allocated or not loads:
        raise ELFStorageError("allocated sections and LOAD segments required")
    return {"allocated_sections": allocated, "load_segments": loads}
