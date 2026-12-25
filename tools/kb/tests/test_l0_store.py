"""Unit and round-trip tests for `kb.sh2` decoding and `kb.l0_store`."""

from __future__ import annotations

import csv
import hashlib
import struct
from typing import TYPE_CHECKING, Any, cast

import pytest

from kb import l0_store, repo, sh2

if TYPE_CHECKING:
    from pathlib import Path


def _make_rom(
    words_by_addr: dict[int, int],
    data_by_addr: dict[int, bytes] | None = None,
    size: int = 0x4000,
) -> bytes:
    buf = bytearray(size)
    for addr, word in words_by_addr.items():
        struct.pack_into(">H", buf, addr, word)
    for addr, payload in (data_by_addr or {}).items():
        buf[addr : addr + len(payload)] = payload
    return bytes(buf)


def _write_ranges(export_dir: Path, rows: list[tuple[str, str, int]]) -> None:
    with (export_dir / "function_ranges.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(l0_store.RANGE_FIELDS)
        for fa, start, length in rows:
            writer.writerow((fa, start, str(length)))


def _write_refs_v2(export_dir: Path, rows: list[tuple[str, str, str, str]]) -> None:
    (export_dir / "function_references.csv").write_text(
        l0_store.render_references_v2_csv(rows),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# sh2 mnemonic / reference_width / disasm / token_shape
# ---------------------------------------------------------------------------


def test_sh2_mnemonic_reference_width_and_unknown():
    assert sh2.mnemonic(0x0009) == "nop"
    assert sh2.mnemonic(0x000B) == "rts"
    assert sh2.mnemonic(0x410B) == "jsr"
    assert sh2.mnemonic(0xB010) == "bsr"
    assert sh2.mnemonic(0x0103) == "bsrf"
    assert sh2.mnemonic(0xA004) == "bra"
    assert sh2.mnemonic(0xD402) == "mov.l"
    assert sh2.mnemonic(0x9001) == "mov.w"
    assert sh2.mnemonic(0xF7F9) == "fmov.s"
    assert sh2.mnemonic(0x0000) == "movi20"
    assert sh2.mnemonic(0x0001) == "movi20s"
    assert sh2.mnemonic(0x006B) == "rts/n"
    assert sh2.mnemonic(0x017B) == "rtv/n"
    assert sh2.mnemonic(0x8752) == "bst"
    assert sh2.mnemonic(0x4384) == "divu"
    assert sh2.mnemonic(0x479C) == "shad"
    assert sh2.mnemonic(0x4C0D) == "shld"

    for bad_word in (0x2003, 0x3001, 0x3009, 0x0038, 0xF00F, 0xFFFF):
        assert sh2.mnemonic(bad_word) == "unknown"
        assert sh2.token_shape(bad_word) == "unknown"
        assert sh2.disasm(bad_word, 0x1000) == f".word 0x{bad_word:04x}"

    assert sh2.reference_width("mov.b") == 1
    assert sh2.reference_width("_mov.b") == 1
    assert sh2.reference_width("mov.w") == 2
    assert sh2.reference_width("_mov.w") == 2
    assert sh2.reference_width("mov.l") == 4
    assert sh2.reference_width("_mov.l") == 4
    assert sh2.reference_width("fmov.s") == 0
    assert sh2.reference_width("mova") == 0
    assert sh2.reference_width("jsr") == 0


def test_sh2_token_shape_preserves_high_registers_and_disasm_movi20():
    # High registers r10..r15 and fr10..fr15 must never collapse to r1#/fr1#.
    assert sh2.token_shape(0x2FD6) == "mov.l r13,@-r15"
    assert sh2.token_shape(0x6DF6) == "mov.l @r15+,r13"
    assert sh2.token_shape(0x34EC) == "add r14,r4"
    assert sh2.token_shape(0x7FFC) == "add #,r15"
    assert sh2.token_shape(0xFE4D) == "fneg fr14"
    assert sh2.token_shape(0xFBC0) == "fadd fr12,fr11"
    assert sh2.token_shape(0xF7F9) == "fmov.s @r15+,fr7"
    assert sh2.token_shape(0x0012) == "stc gbr,r0"
    assert sh2.token_shape(0x4F22) == "sts.l pr,@-r15"
    assert sh2.token_shape(0x4F06) == "lds.l @r15+,mach"
    assert sh2.token_shape(0x4F16) == "lds.l @r15+,macl"
    assert sh2.token_shape(0x405A) == "lds r0,fpul"
    assert sh2.token_shape(0x416A) == "lds r1,fpscr"
    assert sh2.token_shape(0x450E) == "ldc r5,sr"
    assert sh2.token_shape(0xD405) == "mov.l @(#,pc),r4"
    assert sh2.disasm(0xD405, 0x1000) == "mov.l @(0x00001018),r4"
    assert sh2.disasm(0x7FFC, 0x1000) == "add #-0x4,r15"

    # Full 20-bit immediate disassembly for movi20 / movi20s when next_word is supplied.
    assert sh2.disasm(0x0320, 0x1000, next_word=0x1234) == "movi20 #0x21234,r3"
    assert sh2.disasm(0x03F0, 0x1000, next_word=0xFFFF) == "movi20 #-0x1,r3"
    assert sh2.disasm(0x0411, 0x1000, next_word=0x0002) == "movi20s #0x1000200,r4"
    assert sh2.disasm(0x04F1, 0x1000, next_word=0xFFFF) == "movi20s #-0x100,r4"

    # Exhaustive consistency across all 65,536 16-bit encodings.
    for word in range(0x10000):
        mn = sh2.mnemonic(word)
        shape = sh2.token_shape(word)
        text = sh2.disasm(word, 0x1000)
        if mn == "unknown":
            assert shape == "unknown"
            assert text.startswith(".word 0x")
        else:
            assert shape.split()[0] == mn
            assert text.split()[0] == mn


# ---------------------------------------------------------------------------
# l0_store ranges, bodies, owners, instructions_at, derive_sites
# ---------------------------------------------------------------------------


def test_discontiguous_dispatch_cutouts_merged_fragments_and_shared_tails(tmp_path):
    # Function 0x1000 has a dispatch table cutout [0x1006, 0x1010) and a merged
    # fragment at 0x1040. Function 0x1020 shares the tail [0x1040, 0x1048).
    rom = _make_rom(
        {
            0x1000: 0xD403,  # mov.l @(0x1010),r4  (ord 0)
            0x1002: 0x440B,  # jsr @r4             (ord 1)
            0x1004: 0x0009,  # nop                 (ord 2)
            # 0x1006..0x100F: inline jump table / cutout
            0x1010: 0xB008,  # bsr 0x1024          (ord 3)
            0x1012: 0x0009,  # nop                 (ord 4)
            # Function 0x1020 body
            0x1020: 0x0103,  # bsrf r1 (NOT a jsr/bsr site)
            0x1022: 0x430B,  # _jsr @r3 in delay slot of bsrf (MUST be excluded from sites)
            0x1024: 0xA00C,  # bra 0x1040 (NOT a jsr/bsr site)
            0x1026: 0x0009,  # nop
            # Shared tail [0x1040, 0x1048)
            0x1040: 0x420B,  # jsr @r2  (ord 5 in 0x1000, ord 4 in 0x1020)
            0x1042: 0x0009,  # nop
            0x1044: 0x000B,  # rts
            0x1046: 0x0009,  # nop
        }
    )
    _write_ranges(
        tmp_path,
        [
            ("00001000", "00001000", 6),
            ("00001000", "00001010", 4),
            ("00001000", "00001040", 8),
            ("00001020", "00001020", 8),
            ("00001020", "00001040", 8),
        ],
    )

    ranges = l0_store.read_ranges(tmp_path)
    assert ranges == {
        0x1000: ((0x1000, 6), (0x1010, 4), (0x1040, 8)),
        0x1020: ((0x1020, 8), (0x1040, 8)),
    }

    bods = l0_store.bodies_from_dir(tmp_path, image_data=rom)
    assert bods[0x1000] == (0x1000, 0x1002, 0x1004, 0x1010, 0x1012, 0x1040, 0x1042, 0x1044, 0x1046)
    assert bods[0x1020] == (0x1020, 0x1022, 0x1024, 0x1026, 0x1040, 0x1042, 0x1044, 0x1046)

    owners = l0_store.owners_of_addresses_from_dir(
        tmp_path, [0x1000, 0x1008, 0x1020, 0x1040, 0x1041, 0x2000], image_data=rom
    )
    assert owners == {
        0x1000: [0x1000],
        0x1020: [0x1020],
        0x1040: [0x1000, 0x1020],
    }

    at_shared = l0_store.instructions_at_from_dir(tmp_path, 0x1040, image_data=rom)
    assert at_shared == [
        (0x1000, 5, "jsr @r2"),
        (0x1020, 4, "jsr @r2"),
    ]
    assert l0_store.instructions_at_from_dir(tmp_path, 0x1008, image_data=rom) == []

    # derive_sites: ONLY non-delay-slot jsr (0x4n0B) and bsr (0xBnnn), never bsrf/bra/_jsr.
    sites = l0_store.derive_sites(tmp_path, image_data=rom)
    assert sites == {
        ("00001000", "00001002"): (1, "jsr"),
        ("00001000", "00001010"): (3, "bsr"),
        ("00001000", "00001040"): (5, "jsr"),
        ("00001020", "00001040"): (4, "jsr"),
    }


def test_four_byte_movi20_stepping_and_disasm(tmp_path):
    rom = _make_rom(
        {
            0x1000: 0x0120,  # movi20 #0x21234,r1 (4 bytes: 0x1000..0x1003)
            0x1002: 0x1234,  # immediate halfword (NOT an instruction start)
            0x1004: 0x0009,  # nop
        }
    )
    _write_ranges(tmp_path, [("00001000", "00001000", 6)])
    assert l0_store.bodies_from_dir(tmp_path, image_data=rom) == {0x1000: (0x1000, 0x1004)}
    assert l0_store.owners_of_addresses_from_dir(
        tmp_path, [0x1000, 0x1002, 0x1004], image_data=rom
    ) == {
        0x1000: [0x1000],
        0x1004: [0x1000],
    }
    assert l0_store.instructions_at_from_dir(tmp_path, 0x1000, image_data=rom) == [
        (0x1000, 0, "movi20 #0x21234,r1"),
    ]


def test_v2_fail_closed_without_image_and_bounds_errors(tmp_path):
    _write_ranges(tmp_path, [("00001000", "00001000", 4)])
    # Fail closed: v2 directory with no manifest/known layout and image_data=None must error.
    with pytest.raises(l0_store.L0StoreError):
        l0_store.bodies_from_dir(tmp_path)
    with pytest.raises(l0_store.L0StoreError):
        l0_store.owners_of_addresses_from_dir(tmp_path, [0x1000])

    # Out-of-bounds range against small image must raise L0StoreError, not IndexError.
    tiny_rom = b"\x00\x09" * 4
    with pytest.raises(l0_store.L0StoreError):
        l0_store.bodies_from_dir(tmp_path, image_data=tiny_rom)
    with pytest.raises(l0_store.L0StoreError):
        l0_store.owners_of_addresses_from_dir(tmp_path, [0x1000], image_data=tiny_rom)


@pytest.mark.parametrize(
    ("csv_text", "reason"),
    [
        ("bad,header,cols\n", "wrong header"),
        ("func_addr,start,len\n00001000,00001000,0\n", "zero len"),
        ("func_addr,start,len\n00001000,00001000,-2\n", "negative len"),
        ("func_addr,start,len\n00001000,00001000,+4\n", "leading plus sign"),
        ("func_addr,start,len\n00001000,00001000, 4\n", "leading whitespace"),
        ("func_addr,start,len\n00001000,00001000,4 \n", "trailing whitespace"),
        ("func_addr,start,len\n00001000,00001000,04\n", "leading zero"),
        ("func_addr,start,len\n00001000,00001000,3\n", "odd len"),
        ("func_addr,start,len\n00001000,fffffffe,4\n", "32-bit overflow"),
        ("func_addr,start,len\n00001000,00001010,4\n00001000,00001000,4\n", "unsorted"),
        ("func_addr,start,len\n00001000,00001000,6\n00001000,00001004,4\n", "overlapping"),
        ("func_addr,start,len\n00001000,00001000,4\n00001000,00001004,4\n", "adjacent non-maximal"),
        ("func_addr,start,len\n1000,00001000,4\n", "short hex"),
        ("func_addr,start,len\n00001000,00001000\n", "missing column"),
    ],
)
def test_read_ranges_rejects_invalid_inputs(tmp_path, csv_text, reason):
    (tmp_path / "function_ranges.csv").write_text(csv_text, encoding="utf-8")
    with pytest.raises((l0_store.L0StoreError, ValueError), match="."):
        l0_store.read_ranges(tmp_path)


# ---------------------------------------------------------------------------
# Compaction, pool+flow elision, tombstones, delay slots, RAM/IO, queries
# ---------------------------------------------------------------------------


def test_compact_expand_pool_flow_tombstones_delay_slots_and_queries(tmp_path):
    # Layout of function 0x1000 (28 bytes, 0x1000..0x101B):
    # 0x1000 (ord 0): mov.l @(0x1040),r4 -> pool 0x1040 holds 0xFFFF1234 (read elided, data kept)
    # 0x1002 (ord 1): mov.w @(0x103E),r1 -> pool 0x103E omitted by Ghidra -> -read tombstone
    # 0x1004 (ord 2): mov.l @r4,r0       -> non-PC-relative ROM read at 0x1044 (kept, width=4)
    # 0x1006 (ord 3): mov.b r0,@r4       -> RAM write at 0xFFFF1234 (>= ROM_HI -> width=0)
    # 0x1008 (ord 4): bt 0x1014          -> conditional_jump to 0x1014 (elided!)
    # 0x100A (ord 5): bsr 0x1020         -> unconditional_call to 0x1020 (elided!)
    # 0x100C (ord 6): mov.b r0,@r4       -> delay slot (_mov.b) write to 0xFFFF1235
    # 0x100E (ord 7): bra 0x1020         -> Ghidra flow override: unconditional_call instead of
    #                                       unconditional_jump -> emits tombstone
    #                                       + keeps unconditional_call!
    # 0x1010 (ord 8): nop                -> delay slot (_nop)
    # 0x1012 (ord 9): bra 0x1018         -> normal unconditional_jump to 0x1018 (elided!)
    # 0x1014 (ord 10): mov.l @(0x1040),r5 -> pool read (Note: delay slot of bra at 0x1012!)
    # 0x1016 (ord 11): mov.l @(0x1040),r6 -> normal mov.l pool read of 0xFFFF1234 (elided!)
    # 0x1018 (ord 12): rts               -> return
    # 0x101A (ord 13): mov.l @r4,r0      -> delay slot (_mov.l) read to 0x1040
    rom = _make_rom(
        {
            0x1000: 0xD40F,  # ((0x1000 & ~3) + 4 + 15*4) = 0x1040
            0x1002: 0x911C,  # 0x1002 + 4 + 28*2 = 0x103E
            0x1004: 0x6042,  # mov.l @r4,r0
            0x1006: 0x2400,  # mov.b r0,@r4
            0x1008: 0x8904,  # bt 0x1008 + 4 + 4*2 = 0x1014
            0x100A: 0xB009,  # bsr 0x100A + 4 + 9*2 = 0x1020
            0x100C: 0x2400,  # _mov.b r0,@r4
            0x100E: 0xA007,  # bra 0x100E + 4 + 7*2 = 0x1020 (overridden to call)
            0x1010: 0x0009,  # _nop
            0x1012: 0xA001,  # bra 0x1012 + 4 + 1*2 = 0x1018
            0x1014: 0x0009,  # _nop (delay slot of bra at 0x1012)
            0x1016: 0xD60A,  # ((0x1016 & ~3) + 4 + 10*4) = 0x1040
            0x1018: 0x000B,  # rts
            0x101A: 0x6042,  # _mov.l @r4,r0 (delay slot of rts)
        },
        data_by_addr={
            0x103E: bytes.fromhex("1234"),
            0x1040: bytes.fromhex("ffff1234"),
            0x1044: bytes.fromhex("deadbeef"),
        },
    )
    ranges: dict[int, tuple[tuple[int, int], ...]] = {0x1000: ((0x1000, 28),)}
    _write_ranges(tmp_path, [("00001000", "00001000", 28)])

    raw = [
        ("00001000", "00001000", "0", "mov.l", "00001040", "4", "ffff1234", "read"),
        ("00001000", "00001000", "0", "mov.l", "ffff1234", "0", "", "data"),
        # 0x1002 -> 0x103E intentionally absent -> -read tombstone
        ("00001000", "00001004", "2", "mov.l", "00001044", "4", "deadbeef", "read"),
        ("00001000", "00001006", "3", "mov.b", "ffff1234", "0", "", "write"),
        ("00001000", "00001008", "4", "bt", "00001014", "0", "", "conditional_jump"),
        ("00001000", "0000100a", "5", "bsr", "00001020", "0", "", "unconditional_call"),
        ("00001000", "0000100c", "6", "_mov.b", "ffff1235", "0", "", "write"),
        ("00001000", "0000100e", "7", "bra", "00001020", "0", "", "unconditional_call"),
        ("00001000", "00001012", "9", "bra", "00001018", "0", "", "unconditional_jump"),
        ("00001000", "00001016", "11", "mov.l", "00001040", "4", "ffff1234", "read"),
        ("00001000", "0000101a", "13", "_mov.l", "00001040", "4", "ffff1234", "read"),
    ]

    compacted = l0_store.compact_references(raw, ranges, rom)
    # Trivial pool reads and PC-relative flow refs are elided:
    assert ("00001000", "00001000", "00001040", "read") not in compacted
    assert ("00001000", "00001016", "00001040", "read") not in compacted
    assert ("00001000", "00001008", "00001014", "conditional_jump") not in compacted
    assert ("00001000", "0000100a", "00001020", "unconditional_call") not in compacted
    assert ("00001000", "00001012", "00001018", "unconditional_jump") not in compacted
    # Tombstones emitted for missing pool read and overridden bra->call:
    assert ("00001000", "00001002", "0000103e", "-read") in compacted
    assert ("00001000", "0000100e", "00001020", "-unconditional_jump") in compacted
    assert ("00001000", "0000100e", "00001020", "unconditional_call") in compacted

    # Reject raw input rows whose ref_type starts with "-".
    with pytest.raises(l0_store.L0StoreError):
        l0_store.compact_references([("00001000", "00001002", "0000103e", "-read")], ranges, rom)

    _write_refs_v2(tmp_path, compacted)
    assert l0_store.check_compact_references(tmp_path, ranges, rom) == []
    rebuilt = l0_store.read_references(tmp_path, image_data=rom)
    assert [r.to_csv_row() for r in rebuilt] == raw

    # check_compact_references catches unelided trivial pool/flow refs and invalid tombstones.
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    _write_refs_v2(bad_dir, [*compacted, ("00001000", "00001000", "00001040", "read")])
    errs = l0_store.check_compact_references(bad_dir, ranges, rom)
    assert len(errs) == 1 and "unelided trivial read" in errs[0]

    _write_refs_v2(bad_dir, [*compacted, ("00001000", "00001004", "00001044", "-read")])
    errs = l0_store.check_compact_references(bad_dir, ranges, rom)
    assert len(errs) == 1 and "invalid tombstone" in errs[0]

    # Duplicate rows and duplicate tombstones are rejected even without l0.normalize().
    _write_refs_v2(bad_dir, [*compacted, ("00001000", "00001004", "00001044", "read")])
    errs = l0_store.check_compact_references(bad_dir, ranges, rom)
    assert len(errs) == 1 and "duplicate reference row" in errs[0]

    _write_refs_v2(bad_dir, [*compacted, ("00001000", "00001002", "0000103e", "-read")])
    errs = l0_store.check_compact_references(bad_dir, ranges, rom)
    assert len(errs) == 1 and "duplicate reference row" in errs[0]

    # References outside ranges[func_addr] (foreign function or movi20 second halfword) fail.
    rom_movi = _make_rom(
        {
            0x1000: 0x0120,  # movi20 #0x21234,r1 (4 bytes: 0x1000..0x1003)
            0x1002: 0x1234,  # second halfword (NOT an instruction start)
            0x1004: 0x0009,  # nop
            0x1020: 0x0009,  # nop in a separate function 0x1020
        }
    )
    movi_ranges: dict[int, tuple[tuple[int, int], ...]] = {
        0x1000: ((0x1000, 6),),
        0x1020: ((0x1020, 2),),
    }
    for bad_row in (
        ("00001000", "00001002", "ffff1000", "read"),  # second halfword of movi20
        ("00001000", "00001020", "ffff1000", "read"),  # inside another function's body
        ("00001000", "00001030", "ffff1000", "read"),  # outside all function bodies
    ):
        _write_refs_v2(bad_dir, [bad_row])
        errs = l0_store.check_compact_references(bad_dir, movi_ranges, rom_movi)
        assert len(errs) == 1 and "outside body of function 00001000" in errs[0]

    # True streaming path (need_ordinal=False, sorted_output=False) yields the exact same multiset.
    streamed = list(
        l0_store.iter_references_from_dir(
            tmp_path, data=rom, ranges=ranges, need_ordinal=False, sorted_output=False
        )
    )
    assert all(r.ordinal is None for r in streamed)
    assert len(streamed) == len(raw)
    assert {r._replace(ordinal=None) for r in rebuilt} == set(streamed)

    # Filter flags: include_pool_reads / include_flow_refs omit only trivial PC-relative rows.
    no_pool = l0_store.read_references(tmp_path, image_data=rom, include_pool_reads=False)
    assert ("00001000", "00001000", "00001040", "read") not in {
        (r.func_addr, r.ins_addr, r.ref_addr, r.ref_type) for r in no_pool
    }
    assert ("00001000", "00001004", "00001044", "read") in {
        (r.func_addr, r.ins_addr, r.ref_addr, r.ref_type) for r in no_pool
    }
    no_flow = l0_store.read_references(tmp_path, image_data=rom, include_flow_refs=False)
    assert ("00001000", "00001008", "00001014", "conditional_jump") not in {
        (r.func_addr, r.ins_addr, r.ref_addr, r.ref_type) for r in no_flow
    }
    assert ("00001000", "0000100e", "00001020", "unconditional_call") in {
        (r.func_addr, r.ins_addr, r.ref_addr, r.ref_type) for r in no_flow
    }

    # references_to: tombstoned pool absent; pool, branch, call, tail-call override, RAM present.
    assert l0_store.references_to_from_dir(tmp_path, 0x103E, image_data=rom) == []
    assert l0_store.references_to_from_dir(tmp_path, 0x1014, image_data=rom) == [
        {
            "function": 0x1000,
            "site": 0x1008,
            "mnemonic": "bt",
            "width": "0",
            "value": "",
            "type": "conditional_jump",
        },
    ]
    assert l0_store.references_to_from_dir(tmp_path, 0x1018, image_data=rom) == [
        {
            "function": 0x1000,
            "site": 0x1012,
            "mnemonic": "bra",
            "width": "0",
            "value": "",
            "type": "unconditional_jump",
        },
    ]
    assert l0_store.references_to_from_dir(tmp_path, 0x1020, image_data=rom) == [
        {
            "function": 0x1000,
            "site": 0x100A,
            "mnemonic": "bsr",
            "width": "0",
            "value": "",
            "type": "unconditional_call",
        },
        {
            "function": 0x1000,
            "site": 0x100E,
            "mnemonic": "bra",
            "width": "0",
            "value": "",
            "type": "unconditional_call",
        },
    ]
    refs_1040 = l0_store.references_to_from_dir(tmp_path, 0x1040, image_data=rom)
    assert [(r["site"], r["mnemonic"], r["value"]) for r in refs_1040] == [
        (0x1000, "mov.l", "ffff1234"),
        (0x1016, "mov.l", "ffff1234"),
        (0x101A, "_mov.l", "ffff1234"),
    ]

    # literal_references_to: normalizes value &= MASK and excludes delay-slot `_mov.l`.
    lits = l0_store.literal_references_to_from_dir(tmp_path, 0xFFFF1234, image_data=rom)
    assert lits == l0_store.literal_references_to_from_dir(tmp_path, 0x1_FFFF1234, image_data=rom)
    assert [item["site"] for item in lits] == [0x1000, 0x1016]

    lits_deadbeef = l0_store.literal_references_to_from_dir(tmp_path, 0xDEADBEEF, image_data=rom)
    assert len(lits_deadbeef) == 1 and lits_deadbeef[0]["site"] == 0x1004


def test_read_shape_tokens_v2(tmp_path):
    rom = _make_rom({0x1000: 0x2FD6, 0x1002: 0xD402, 0x1004: 0x000B, 0x1006: 0x0009})
    v2_dir = tmp_path / "v2"
    v2_dir.mkdir()
    _write_ranges(v2_dir, [("00001000", "00001000", 8)])

    expected = {
        "00001000": ("mov.l r13,@-r15", "mov.l @(#,pc),r4", "rts", "nop"),
    }
    assert l0_store.read_shape_tokens(v2_dir, image_data=rom) == expected


def test_all_consumers_work_on_v2_l0_exports(tmp_path):
    """All routed L0 consumers operate end-to-end on v2 exports without tokens/sites CSVs."""
    from kb.adapters import interp as interp_adapter

    from kb import derive, l0graph, match, read, sites
    from tools import census_homology, rom_correspondence

    root = tmp_path / "repo"
    # Function 0x1000:
    #   0x1000: mov.l @(0x1020),r4  (pool holds 0xFFFF1234)
    #   0x1002: mov.b @r4,r0        (RAM load at 0xFFFF1234 via literal pair)
    #   0x1004: bsr 0x1010          (unconditional_call -> 0x1010, elided in v2)
    #   0x1006: nop                 (delay slot)
    #   0x1008: rts
    #   0x100A: nop
    # Function 0x1010:
    #   0x1010: rts
    #   0x1012: nop
    rom = _make_rom(
        {
            0x1000: 0xD407,  # (0x1000 & ~3) + 4 + 7*4 = 0x1020
            0x1002: 0x6040,  # mov.b @r4,r0
            0x1004: 0xB004,  # bsr 0x1004 + 4 + 4*2 = 0x1010
            0x1006: 0x0009,  # nop
            0x1008: 0x000B,  # rts
            0x100A: 0x0009,  # nop
            0x1010: 0x000B,  # rts
            0x1012: 0x0009,  # nop
        },
        data_by_addr={0x1020: bytes.fromhex("ffff1234")},
        size=0x2000,
    )
    img_sha = hashlib.sha256(rom).hexdigest()
    (root / "rom-images" / "T2").mkdir(parents=True)
    (root / "rom-images" / "T2" / "T2.bin").write_bytes(rom)
    (root / "rom-images" / "roms.csv").write_text(
        f"path,rom,sha256,note\nT2/T2.bin,T2,{img_sha},synthetic\n",
        encoding="utf-8",
    )
    (root / "rom-images" / "homology.toml").write_text(
        '[family.test]\nkind = "exact-code"\nmembers = ["T2"]\ncanonical = "T2"\n'
        'mcu = "SH7058"\nsame_address_inheritance = false\nlayouts = { t2 = "T2" }\n',
        encoding="utf-8",
    )
    (root / "tools" / "kb").mkdir(parents=True)
    (root / "tools" / "kb" / "config.toml").write_text(
        '[mcu.SH7058]\nrom = ["00000000", "00100000"]\n'
        'ram = ["ffff0000", "ffffc000"]\nio = ["ffffc000", "100000000"]\n'
        '[l0.census.t2]\ninterp = "defs/registries/T2.interp.csv"\n',
        encoding="utf-8",
    )
    (root / "defs" / "registries").mkdir(parents=True)
    (root / "defs" / "registries" / "T2.interp.csv").write_text(
        "family,kernel,wrapper\n", encoding="utf-8"
    )

    l0_dir = root / "l0" / "t2"
    l0_dir.mkdir(parents=True)
    (l0_dir / "manifest.toml").write_text(
        f'layout = "t2"\nimage = "T2"\nimage_sha256 = "{img_sha}"\n[census]\nkernels = []\n',
        encoding="utf-8",
    )
    (l0_dir / "funcs.csv").write_text(
        "addr,size,is_thunk,is_external\n00001000,12,false,false\n00001010,4,false,false\n",
        encoding="utf-8",
    )
    (l0_dir / "calls.csv").write_text("src,dst\n00001000,00001010\n", encoding="utf-8")
    (l0_dir / "function_signatures.csv").write_text(
        "addr,size,instructions,exact_sha256,mnemonic_sha256,shape_sha256\n"
        f"00001000,12,6,{'a' * 64},{'b' * 64},{'c' * 64}\n"
        f"00001010,4,2,{'d' * 64},{'e' * 64},{'f' * 64}\n",
        encoding="utf-8",
    )
    ranges: dict[int, tuple[tuple[int, int], ...]] = {
        0x1000: ((0x1000, 12),),
        0x1010: ((0x1010, 4),),
    }
    (l0_dir / "function_ranges.csv").write_text(
        l0_store.render_ranges_csv(ranges), encoding="utf-8"
    )
    # Compacted 4-col refs: 0x1000->0x1020 pool read and 0x1004->0x1010 bsr are elided!
    (l0_dir / "function_references.csv").write_text(
        l0_store.render_references_v2_csv([("00001000", "00001002", "ffff1234", "read")]),
        encoding="utf-8",
    )
    assert not (l0_dir / "function_tokens.csv").exists()
    assert not (l0_dir / "function_sites.csv").exists()

    # 1. derive
    assert derive.bodies("t2", root) == {
        0x1000: (0x1000, 0x1002, 0x1004, 0x1006, 0x1008, 0x100A),
        0x1010: (0x1010, 0x1012),
    }
    pairs = derive.literal_pairs("t2", root)
    assert len(pairs) == 1 and pairs[0].address == 0xFFFF1234 and pairs[0].ins == 0x1002

    # 2. sites
    assert sites.bodies("t2", root) == derive.bodies("t2", root)
    assert 0x1020 in sites.references("t2", root)[0x1000]
    assert 0xFFFF1234 in sites.references("t2", root)[0x1000]
    assert 0xFFFF1234 in sites.references("t2", root, effective=True)[0x1002]
    assert dict(sites.calls("t2", root)) == {0x1000: {0x1010}, 0x1010: {0x1000}}

    # 3. match
    code = match.code("t2", root)
    assert (0x1010, "call") in code.touches(0x1004)
    assert (0xFFFF1234, "literal") in code.touches(0x1000)

    # 4. l0graph
    layout = repo.layout("t2", root)
    spaces = {
        "rom": (0, 0x100000),
        "ram": (0xFFFF0000, 0xFFFFC000),
        "io": (0xFFFFC000, 0x100000000),
    }
    rows = cast("dict[str, Any]", l0graph.l0_rows(layout, spaces, root))
    assert rows["calls"][0]["props"]["sites"] == [0x1004]
    acc_sites = l0graph.access_sites("t2", root)
    assert acc_sites[0xFFFF1234][0x1000] == (
        (0x1000, "literal"),
        (0x1002, "load"),
        (0x1002, "read"),
    )

    # 5. read
    assert read.instructions_at("t2", 0x1004, root) == [(0x1000, 2, "bsr 0x00001010")]
    assert [r["site"] for r in read.references_to("t2", 0x1010, root)] == [0x1004]
    lits = read.literal_references_to("t2", 0xFFFF1234, root)
    assert len(lits) == 1 and lits[0]["site"] == 0x1000 and lits[0]["pool"] == 0x1020

    # 6. adapters.interp
    assert interp_adapter._owners(root, "t2", {0x1004, 0x1012}) == {
        0x1004: [0x1000],
        0x1012: [0x1010],
    }

    # 7. rom_correspondence & census_homology
    assert rom_correspondence.read_function_sites(l0_dir, image_data=rom) == {
        ("00001000", "00001004"): (2, "bsr")
    }
    refs = rom_correspondence.read_function_references(l0_dir, image_data=rom)
    assert {(r.ins_addr, r.ref_addr, r.ref_type) for r in refs} == {
        ("00001000", "00001020", "read"),
        ("00001002", "ffff1234", "read"),
        ("00001004", "00001010", "unconditional_call"),
    }
    tokens = census_homology.read_tokens(l0_dir, image_data=rom)
    assert tokens["00001010"] == ("rts", "nop")


def test_sh2a_32bit_disp12_and_bitop_instruction_stepping():
    # Valid 4-byte SH-2A disp12 encodings from Ghidra's SuperH SH-2A SLEIGH:
    # - 0x3a81 0x3ae3: fmov.s @(disp12), ... (next_word top nibble 3 <= 9)
    # - 0x3079 0x3548: bld.b #7, @(disp12, r0) (bit7=0, next_word top nibble 3 in SH2A_BIT_SUBOPS)
    # Invalid 2-byte fallbacks:
    # - 0x3a81 0xa000: next_word top nibble 0xA > 9 (not 4-byte)
    # - 0x3089 0x3548: bit7=1 (not 4-byte)
    # - 0x3079 0x7000: next_word top nibble 0x7 not in SH2A_BIT_SUBOPS (not 4-byte)
    assert sh2.insn_length(0x3A81, 0x3AE3) == 4
    assert sh2.insn_length(0x3079, 0x3548) == 4
    assert sh2.insn_length(0x3A81, 0xA000) == 2
    assert sh2.insn_length(0x3089, 0x3548) == 2
    assert sh2.insn_length(0x3079, 0x7000) == 2

    # Build a 20-byte synthetic function where 0x3079 0x9002 would otherwise
    # synthesize a spurious PC-relative read on the trailing halfword 0x9002 if
    # mis-stepped as two 2-byte words.
    code = bytes.fromhex(
        "30793548"  # +0: 4B bld.b
        "3a819002"  # +4: 4B movu.w (trailing 0x9002 must NOT synthesize a pool read!)
        "3a81a000"  # +8: 2B + +10: 2B bra
        "0009"  # +12: 2B nop (delay slot)
        "000b"  # +14: 2B rts
        "0009"  # +16: 2B nop
    )
    rom = bytearray(0x2000)
    rom[0x1000 : 0x1000 + len(code)] = code
    data = bytes(rom)
    ranges: dict[int, tuple[tuple[int, int], ...]] = {0x1000: ((0x1000, len(code)),)}
    addrs = list(l0_store._iter_range_insns(0x1000, len(code), data))
    assert addrs == [0x1000, 0x1004, 0x1008, 0x100A, 0x100C, 0x100E, 0x1010]
    assert not l0_store._addr_in_span(0x1002, 0x1000, 0x1000 + len(code), data)
    assert not l0_store._addr_in_span(0x1006, 0x1000, 0x1000 + len(code), data)
    assert l0_store._addr_in_span(0x100A, 0x1000, 0x1000 + len(code), data)

    # Round-trip reference compaction/expansion must not synthesize a pool read at 0x1006.
    compacted = l0_store.compact_references([], ranges, data)
    assert all(ia != "00001006" for _, ia, _, _ in compacted)
    expanded = l0_store.expand_references_4col(compacted, ranges, data)
    assert all(ref.ins_addr != "00001006" for ref in expanded)


# ---------------------------------------------------------------------------
# Full tracked v2 L0 invariant verification (slow)
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.xdist_group("kb-full")
def test_all_tracked_l0_v2_invariants():
    layouts = [lay for lay in repo.layouts().values() if repo.has_l0(lay)]
    assert layouts

    for lay in layouts:
        base = repo.ROOT / repo.L0 / lay.id
        data = l0_store.resolve_image_bytes(base)
        assert (base / "function_ranges.csv").is_file()
        assert not (base / "function_tokens.csv").exists()
        assert not (base / "function_sites.csv").exists()

        # 1. Ranges expand to exact function_signatures.csv size, count, and exact_sha256.
        ranges = l0_store.read_ranges(base)
        v2_bodies = l0_store.bodies_from_dir(base, image_data=data)
        with (base / "function_signatures.csv").open(newline="", encoding="utf-8") as source:
            for row in csv.DictReader(source):
                fa = int(row["addr"], 16)
                addrs = v2_bodies[fa]
                digest = hashlib.sha256()
                total_size = 0
                for start, length in ranges[fa]:
                    end = start + length
                    for pc in l0_store._iter_range_insns(start, length, data):
                        word = (data[pc] << 8) | data[pc + 1]
                        next_word = (data[pc + 2] << 8) | data[pc + 3] if pc + 4 <= end else None
                        step = min(sh2.insn_length(word, next_word), end - pc)
                        digest.update(data[pc : pc + step])
                        total_size += step
                assert total_size == int(row["size"]), f"{lay.id}:{row['addr']} size"
                assert len(addrs) == int(row["instructions"]), f"{lay.id}:{row['addr']} count"
                assert digest.hexdigest() == row["exact_sha256"], f"{lay.id}:{row['addr']} sha"

        # 2. Compact 4-col references pass check_compact_references and round-trip cleanly.
        assert l0_store.check_compact_references(base, ranges, data) == []
        rebuilt = l0_store.read_references(base, image_data=data)
        recompacted = l0_store.compact_references(rebuilt, ranges, data)
        assert (
            l0_store.render_references_v2_csv(recompacted).encode("utf-8")
            == (base / "function_references.csv").read_bytes()
        )

        # 3. Fast streaming path matches full reconstructed row count.
        streamed_count = sum(
            1
            for _ in l0_store.iter_references_from_dir(
                base, data=data, ranges=ranges, need_ordinal=False
            )
        )
        assert streamed_count == len(rebuilt)

        # 4. Compact footprint bounds (ranges < 256 KiB; layout total < 6 MiB).
        ranges_size = (base / "function_ranges.csv").stat().st_size
        layout_total = sum(p.stat().st_size for p in base.iterdir() if p.is_file())
        assert ranges_size < 256 * 1024
        assert layout_total < 6 * 1024 * 1024
