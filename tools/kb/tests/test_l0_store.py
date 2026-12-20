"""Unit and round-trip tests for `kb.sh2` decoding and `kb.l0_store`."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path
import struct

import pytest

from kb import l0_store, repo, sh2


def _make_rom(words_by_addr: dict[int, int], data_by_addr: dict[int, bytes] | None = None, size: int = 0x4000) -> bytes:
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


def _write_refs_v1(export_dir: Path, refs: tuple[l0_store.Reference, ...]) -> None:
    with (export_dir / "function_references.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(l0_store.REFERENCE_FIELDS_V1)
        for ref in refs:
            writer.writerow(ref.to_csv_row())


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


def test_sh2_token_shape_preserves_high_registers_and_disasm_consistency():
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
    # fragment at 0x1040. Function 0x1020 shares the tail [0x1040, 0x1046).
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
            0x1022: 0x0009,  # nop
            0x1024: 0xA00C,  # bra 0x1040 (NOT a jsr/bsr site)
            0x1026: 0x0009,  # nop
            # Shared tail [0x1040, 0x1046)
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

    # derive_sites: ONLY jsr (0x4n0B) and bsr (0xBnnn), never bsrf or bra.
    sites = l0_store.derive_sites(tmp_path, image_data=rom)
    assert sites == {
        ("00001000", "00001002"): (1, "jsr"),
        ("00001000", "00001010"): (3, "bsr"),
        ("00001000", "00001040"): (5, "jsr"),
        ("00001020", "00001040"): (4, "jsr"),
    }


def test_four_byte_movi20_stepping(tmp_path):
    rom = _make_rom(
        {
            0x1000: 0x0100,  # movi20 (4 bytes: 0x1000..0x1003)
            0x1002: 0x1234,  # immediate halfword (NOT an instruction start)
            0x1004: 0x0009,  # nop
        }
    )
    _write_ranges(tmp_path, [("00001000", "00001000", 6)])
    assert l0_store.bodies_from_dir(tmp_path, image_data=rom) == {0x1000: (0x1000, 0x1004)}
    assert l0_store.owners_of_addresses_from_dir(tmp_path, [0x1000, 0x1002, 0x1004], image_data=rom) == {
        0x1000: [0x1000],
        0x1004: [0x1000],
    }


@pytest.mark.parametrize(
    ("csv_text", "reason"),
    [
        ("bad,header,cols\n", "wrong header"),
        ("func_addr,start,len\n00001000,00001000,0\n", "zero len"),
        ("func_addr,start,len\n00001000,00001000,-2\n", "negative len"),
        ("func_addr,start,len\n00001000,00001000,3\n", "odd len"),
        ("func_addr,start,len\n00001000,00001010,4\n00001000,00001000,4\n", "unsorted"),
        ("func_addr,start,len\n00001000,00001000,6\n00001000,00001004,4\n", "overlapping"),
        ("func_addr,start,len\n00001000,00001000,4\n00001000,00001004,4\n", "adjacent non-maximal"),
        ("func_addr,start,len\n1000,00001000,4\n", "short hex"),
    ],
)
def test_read_ranges_rejects_invalid_inputs(tmp_path, csv_text, reason):
    (tmp_path / "function_ranges.csv").write_text(csv_text, encoding="utf-8")
    with pytest.raises((l0_store.L0StoreError, ValueError), match="."):
        l0_store.read_ranges(tmp_path)


# ---------------------------------------------------------------------------
# Compaction, tombstones, delay slots, RAM/IO bases, literal_references_to
# ---------------------------------------------------------------------------


def test_compact_expand_tombstones_delay_slots_and_queries(tmp_path):
    # Layout:
    # 0x1000: mov.l @(0x1020),r4 -> pool 0x1020 holds 0xFFFF1234 (Ghidra emits read + data)
    # 0x1002: mov.w @(0x101E),r1 -> pool 0x101E holds 0x1234     (Ghidra omits read -> -read tombstone!)
    # 0x1004: mov.l @r4,r0       -> non-PC-relative ROM read at 0x1024 (kept in 4-col, width=4)
    # 0x1006: mov.b r0,@r4       -> RAM/IO write at 0xFFFF1234 (>= ROM_HI -> width=0, value="")
    # 0x1008: bra 0x100E         -> unconditional_jump to 0x100E
    # 0x100A: mov.b r0,@r4       -> delay slot (_mov.b) write to 0xFFFF1235
    # 0x100C: mov.l @(0x1020),r5 -> another pool read of 0xFFFF1234 (normal read, elided)
    # 0x100E: rts                -> return
    # 0x1010: mov.l r0,@r4       -> delay slot (_mov.l) read to 0x1020 (must NOT match literal_references_to)
    rom = _make_rom(
        {
            0x1000: 0xD407,  # ((0x1000 & ~3) + 4 + 7*4) = 0x1020
            0x1002: 0x910C,  # 0x1002 + 4 + 12*2 = 0x101E
            0x1004: 0x6042,  # mov.l @r4,r0
            0x1006: 0x2400,  # mov.b r0,@r4
            0x1008: 0xA001,  # bra 0x100E
            0x100A: 0x2400,  # _mov.b r0,@r4 (delay slot of bra)
            0x100C: 0xD504,  # ((0x100C & ~3) + 4 + 4*4) = 0x1020
            0x100E: 0x000B,  # rts
            0x1010: 0x6042,  # _mov.l @r4,r0 (delay slot of rts)
        },
        data_by_addr={
            0x101E: bytes.fromhex("1234"),
            0x1020: bytes.fromhex("ffff1234"),
            0x1024: bytes.fromhex("deadbeef"),
        },
    )
    ranges = {0x1000: ((0x1000, 18),)}
    _write_ranges(tmp_path, [("00001000", "00001000", 18)])

    raw = [
        ("00001000", "00001000", "0", "mov.l", "00001020", "4", "ffff1234", "read"),
        ("00001000", "00001000", "0", "mov.l", "ffff1234", "0", "", "data"),
        # Note: intentionally NO `read` row for 0x1002 -> 0x101E!
        ("00001000", "00001004", "2", "mov.l", "00001024", "4", "deadbeef", "read"),
        ("00001000", "00001006", "3", "mov.b", "ffff1234", "0", "", "write"),
        ("00001000", "00001008", "4", "bra", "0000100e", "0", "", "unconditional_jump"),
        ("00001000", "0000100a", "5", "_mov.b", "ffff1235", "0", "", "write"),
        ("00001000", "0000100c", "6", "mov.l", "00001020", "4", "ffff1234", "read"),
        ("00001000", "00001010", "8", "_mov.l", "00001020", "4", "ffff1234", "read"),
    ]

    compacted = l0_store.compact_references(raw, ranges, rom)
    # 0x1000->0x1020 and 0x100c->0x1020 elided; 0x1002->0x101e gets `-read` tombstone.
    assert ("00001000", "00001000", "00001020", "read") not in compacted
    assert ("00001000", "0000100c", "00001020", "read") not in compacted
    assert ("00001000", "00001002", "0000101e", "-read") in compacted
    assert ("00001000", "00001004", "00001024", "read") in compacted
    assert ("00001000", "0000100a", "ffff1235", "write") in compacted

    _write_refs_v2(tmp_path, compacted)
    rebuilt = l0_store.read_references(tmp_path, image_data=rom)
    assert [r.to_csv_row() for r in rebuilt] == raw

    # need_ordinal=False omits ordinal while preserving all other fields.
    no_ord = l0_store.read_references(tmp_path, image_data=rom, need_ordinal=False)
    assert all(r.ordinal is None for r in no_ord)
    assert len(no_ord) == len(raw)

    # include_pool_reads=False omits the two elided PC-relative pool reads.
    no_pool = l0_store.read_references(tmp_path, image_data=rom, include_pool_reads=False)
    assert len(no_pool) == len(raw) - 2
    assert all(
        not (r.ins_addr in ("00001000", "0000100c") and r.ref_type == "read")
        for r in no_pool
    )

    # references_to: tombstoned pool 0x101E must NOT appear; 0x1020 and RAM 0xFFFF1235 must.
    assert l0_store.references_to_from_dir(tmp_path, 0x101E, image_data=rom) == []
    refs_1020 = l0_store.references_to_from_dir(tmp_path, 0x1020, image_data=rom)
    assert refs_1020 == [
        {"function": 0x1000, "site": 0x1000, "mnemonic": "mov.l", "width": "4", "value": "ffff1234", "type": "read"},
        {"function": 0x1000, "site": 0x100C, "mnemonic": "mov.l", "width": "4", "value": "ffff1234", "type": "read"},
        {"function": 0x1000, "site": 0x1010, "mnemonic": "_mov.l", "width": "4", "value": "ffff1234", "type": "read"},
    ]
    assert l0_store.references_to_from_dir(tmp_path, 0xFFFF1235, image_data=rom) == [
        {"function": 0x1000, "site": 0x100A, "mnemonic": "_mov.b", "width": "0", "value": "", "type": "write"},
    ]

    # literal_references_to: matches 0x1000 and 0x100C (`mov.l`), excludes 0x1010 (`_mov.l`).
    lits = l0_store.literal_references_to_from_dir(tmp_path, 0xFFFF1234, image_data=rom)
    assert lits == [
        {
            "function": 0x1000,
            "site": 0x1000,
            "ordinal": 0,
            "mnemonic": "mov.l",
            "pool": 0x1020,
            "width": 4,
            "value_hex": "ffff1234",
            "ref_type": "read",
        },
        {
            "function": 0x1000,
            "site": 0x100C,
            "ordinal": 6,
            "mnemonic": "mov.l",
            "pool": 0x1020,
            "width": 4,
            "value_hex": "ffff1234",
            "ref_type": "read",
        },
    ]
    # Also matches non-PC-relative `mov.l @r4,r0` ROM read at 0x1004 -> 0x1024 (`deadbeef`).
    lits_deadbeef = l0_store.literal_references_to_from_dir(tmp_path, 0xDEADBEEF, image_data=rom)
    assert len(lits_deadbeef) == 1
    assert lits_deadbeef[0]["site"] == 0x1004
    assert lits_deadbeef[0]["pool"] == 0x1024

    # Parity check against v1 8-col file written in a sibling dir.
    v1_dir = tmp_path / "v1"
    v1_dir.mkdir()
    _write_refs_v1(v1_dir, rebuilt)
    assert l0_store.references_to_from_dir(v1_dir, 0x1020) == refs_1020
    assert l0_store.literal_references_to_from_dir(v1_dir, 0xFFFF1234) == lits
    assert l0_store.literal_references_to_from_dir(v1_dir, 0xDEADBEEF) == lits_deadbeef
    assert l0_store.read_references(v1_dir, image_data=rom, include_pool_reads=False) == no_pool


def test_read_shape_tokens_v1_and_v2_parity(tmp_path):
    rom = _make_rom({0x1000: 0x2FD6, 0x1002: 0xD402, 0x1004: 0x000B, 0x1006: 0x0009})
    v2_dir = tmp_path / "v2"
    v2_dir.mkdir()
    _write_ranges(v2_dir, [("00001000", "00001000", 8)])

    v1_dir = tmp_path / "v1"
    v1_dir.mkdir()
    with (v1_dir / "function_tokens.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(("func_addr", "ins_addr", "ordinal", "mnemonic", "shape"))
        writer.writerow(("00001000", "00001000", "0", "mov.l", "mov.l r13,@-r15"))
        writer.writerow(("00001000", "00001002", "1", "mov.l", "mov.l @(symbol),r4"))
        writer.writerow(("00001000", "00001004", "2", "rts", "rts"))
        writer.writerow(("00001000", "00001006", "3", "_nop", "_nop"))

    expected = {
        "00001000": ("mov.l r13,@-r15", "mov.l @(#,pc),r4", "rts", "nop"),
    }
    assert l0_store.read_shape_tokens(v2_dir, image_data=rom) == expected
    assert l0_store.read_shape_tokens(v1_dir, image_data=rom) == expected


# ---------------------------------------------------------------------------
# Full 8-layout v1 -> v2 round-trip verification (slow)
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_all_tracked_l0_round_trip(tmp_path):
    layouts = [lay for lay in repo.layouts().values() if repo.has_l0(lay)]
    assert layouts

    for lay in layouts:
        base = repo.ROOT / repo.L0 / lay.id
        data = l0_store.resolve_image_bytes(base)

        # 1. Single pass over v1 function_tokens.csv: 0 sh2.mnemonic mismatches
        #    and exact v1 body addresses.
        v1_bodies: dict[int, list[int]] = {}
        with (base / "function_tokens.csv").open(newline="", encoding="utf-8") as source:
            for row in csv.DictReader(source):
                fa = int(row["func_addr"], 16)
                pc = int(row["ins_addr"], 16)
                word = (data[pc] << 8) | data[pc + 1]
                assert sh2.mnemonic(word) == row["mnemonic"].lstrip("_"), (
                    f"{lay.id}:{row['ins_addr']} word={word:04x}"
                )
                v1_bodies.setdefault(fa, []).append(pc)
        expected_bodies = {fa: tuple(sorted(addrs)) for fa, addrs in sorted(v1_bodies.items())}

        # 2. Collapse v1 tokens -> function_ranges.csv -> bodies & exact_sha256 parity.
        ranges = l0_store.ranges_from_tokens(base)
        ranges_csv = l0_store.render_ranges_csv(ranges)
        v2_dir = tmp_path / lay.id
        v2_dir.mkdir()
        (v2_dir / "function_ranges.csv").write_text(ranges_csv, encoding="utf-8")

        assert l0_store.read_ranges(v2_dir) == ranges
        v2_bodies = l0_store.bodies_from_dir(v2_dir, image_data=data)
        assert v2_bodies == expected_bodies

        with (base / "function_signatures.csv").open(newline="", encoding="utf-8") as source:
            for row in csv.DictReader(source):
                fa = int(row["addr"], 16)
                addrs = v2_bodies[fa]
                digest = hashlib.sha256()
                total_size = 0
                for pc in addrs:
                    word = (data[pc] << 8) | data[pc + 1]
                    step = sh2.insn_length(word)
                    digest.update(data[pc : pc + step])
                    total_size += step
                assert total_size == int(row["size"]), f"{lay.id}:{row['addr']} size"
                assert len(addrs) == int(row["instructions"]), f"{lay.id}:{row['addr']} count"
                assert digest.hexdigest() == row["exact_sha256"], f"{lay.id}:{row['addr']} sha"

        # 3. 100% byte-identical derive_sites() vs v1 function_sites.csv.
        v1_sites = {}
        with (base / "function_sites.csv").open(newline="", encoding="utf-8") as source:
            for row in csv.DictReader(source):
                v1_sites[(row["func_addr"], row["ins_addr"])] = (int(row["ordinal"]), row["mnemonic"])
        assert l0_store.derive_sites(v2_dir, image_data=data) == v1_sites

        # 4. 100% byte-identical round-trip compact_references -> read_references vs v1 8-col CSV.
        v1_ref_bytes = (base / "function_references.csv").read_bytes()
        with (base / "function_references.csv").open(newline="", encoding="utf-8") as source:
            raw_rows = list(csv.DictReader(source))
        for row in raw_rows:
            pc = int(row["ins_addr"], 16)
            word = (data[pc] << 8) | data[pc + 1]
            assert sh2.mnemonic(word) == row["mnemonic"].lstrip("_"), (
                f"{lay.id}:{row['ins_addr']} ref word={word:04x}"
            )

        compacted = l0_store.compact_references(raw_rows, ranges, data)
        v2_ref_csv = l0_store.render_references_v2_csv(compacted)
        (v2_dir / "function_references.csv").write_text(v2_ref_csv, encoding="utf-8")

        rebuilt = l0_store.read_references(v2_dir, image_data=data)
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(l0_store.REFERENCE_FIELDS_V1)
        for ref in rebuilt:
            writer.writerow(ref.to_csv_row())
        assert buf.getvalue().encode("utf-8") == v1_ref_bytes

        # 5. Substantial disk footprint reduction (ranges < 256 KiB; total v2 < 30% of v1).
        v1_total = sum(p.stat().st_size for p in base.iterdir() if p.is_file())
        other_kept = sum(
            p.stat().st_size
            for p in base.iterdir()
            if p.is_file()
            and p.name not in ("function_tokens.csv", "function_sites.csv", "function_references.csv")
        )
        ranges_size = len(ranges_csv.encode("utf-8"))
        v2_total = other_kept + ranges_size + len(v2_ref_csv.encode("utf-8"))
        assert ranges_size < 256 * 1024
        assert v2_total < v1_total * 0.30
