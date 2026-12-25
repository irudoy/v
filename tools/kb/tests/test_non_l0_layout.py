"""Tests for lightweight non-L0 layouts and direct `.bin` reader bindings."""

import hashlib
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from kb.model import Meaning, Symbol, SymbolKey
from romcore import rom_homology

from kb import checks, graph, match, repo, sites
from kb import compile as kb_compile


def _put_u16(buf: bytearray, addr: int, word: int):
    struct.pack_into(">H", buf, addr, word)


def _put_u32(buf: bytearray, addr: int, val: int):
    struct.pack_into(">I", buf, addr, val)


def _movl_word(pc: int, reg: int, pool: int) -> int:
    assert pool % 4 == 0
    base = (pc & ~3) + 4
    disp, rem = divmod(pool - base, 4)
    assert rem == 0 and 0 <= disp <= 0xFF
    return 0xD000 | (reg << 8) | disp


def _bsr_word(pc: int, target: int) -> int:
    disp = (target - (pc + 4)) // 2
    assert -2048 <= disp <= 2047
    return 0xB000 | (disp & 0xFFF)


def _build_synthetic_pair(tmp_path: Path):
    """Build two tiny SH-2E ROM images (donor 7mfk + target lite) with homologous readers."""
    donor = bytearray(0x4000)
    target = bytearray(0x4000)

    # Reader 1: direct mov.l r4 + 12-word masked body + bsr wrapper
    # Donor reader at 0x2000 -> loads 0x1000 from pool 0x2040, calls 0x2100 via bsr at 0x2008
    # Target reader at 0x2200 -> loads 0x1200 from pool 0x2240, calls 0x2340 via bsr at 0x2208
    body_insns = [
        0x2F86,  # +0: mov.l r8,@-r15
        0x4F22,  # +2: sts.l pr,@-r15
        None,  # +4: mov.l @(pool), r4  <-- table load site
        0x6543,  # +6: mov r4, r5
        None,  # +8: bsr wrapper        <-- call site
        0x0009,  # +10: nop
        0x6003,  # +12: mov r0, r0
        0x7001,  # +14: add #1, r0
        0x6103,  # +16: mov r0, r1
        0x301C,  # +18: add r1, r0
        0x4F26,  # +20: lds.l @r15+, pr
        0x000B,  # +22: rts
        0x68F6,  # +24: mov.l @r15+, r8
    ]
    for idx, word in enumerate(body_insns):
        if word is not None:
            _put_u16(donor, 0x2000 + 2 * idx, word)
            _put_u16(target, 0x2200 + 2 * idx, word)
    _put_u16(donor, 0x2004, _movl_word(0x2004, 4, 0x2040))
    _put_u32(donor, 0x2040, 0x00001000)
    _put_u16(donor, 0x2008, _bsr_word(0x2008, 0x2100))

    _put_u16(target, 0x2204, _movl_word(0x2204, 4, 0x2240))
    _put_u32(target, 0x2240, 0x00001200)
    _put_u16(target, 0x2208, _bsr_word(0x2208, 0x2340))

    # Reader 2: mov.l r4 (base for +0x10 offset) + mov.l r12 (wrapper) + jsr @r12
    # Donor at 0x2400 -> pool 0x2440 = 0x1050 (+0x10 = 0x1060), pool 0x2444 = 0x2120
    # Target at 0x2600 -> pool 0x2640 = 0x1250 (+0x10 = 0x1260), pool 0x2644 = 0x2360
    r2_insns = [
        0x2F86,  # +0
        0x4F22,  # +2
        None,  # +4: mov.l @(pool), r4
        None,  # +6: mov.l @(pool), r12
        0x7410,  # +8: add #16, r4
        0x4C0B,  # +10: jsr @r12
        0x0009,  # +12: nop
        0x6003,  # +14
        0x7002,  # +16
        0x6103,  # +18
        0x4F26,  # +20
        0x000B,  # +22
        0x68F6,  # +24
    ]
    for idx, word in enumerate(r2_insns):
        if word is not None:
            _put_u16(donor, 0x2400 + 2 * idx, word)
            _put_u16(target, 0x2600 + 2 * idx, word)
    _put_u16(donor, 0x2404, _movl_word(0x2404, 4, 0x2440))
    _put_u16(donor, 0x2406, _movl_word(0x2406, 12, 0x2444))
    _put_u32(donor, 0x2440, 0x00001050)
    _put_u32(donor, 0x2444, 0x00002120)

    _put_u16(target, 0x2604, _movl_word(0x2604, 4, 0x2640))
    _put_u16(target, 0x2606, _movl_word(0x2606, 12, 0x2644))
    _put_u32(target, 0x2640, 0x00001250)
    _put_u32(target, 0x2644, 0x00002360)

    # Reader 3: register-reallocated load (r14 in donor vs r12 in target) with separate anchor
    # Donor at 0x2800 (load at 0x2804, anchor at 0x2810..0x2826 -> 12 words)
    # Target at 0x2A00 (load at 0x2A04, anchor at 0x2A10..0x2A26 -> 12 words)
    _put_u16(donor, 0x2800, 0x2F86)
    _put_u16(donor, 0x2802, 0x4F22)
    _put_u16(donor, 0x2804, _movl_word(0x2804, 14, 0x2860))
    _put_u32(donor, 0x2860, 0x00001100)
    _put_u16(target, 0x2A00, 0x2F86)
    _put_u16(target, 0x2A02, 0x4F22)
    _put_u16(target, 0x2A04, _movl_word(0x2A04, 12, 0x2A60))
    _put_u32(target, 0x2A60, 0x00001300)
    for addr in range(0x2806, 0x2810, 2):
        _put_u16(donor, addr, 0x0009)
    for addr in range(0x2A06, 0x2A10, 2):
        _put_u16(target, addr, 0x0009)
    for i in range(12):
        w = 0x7000 | (i + 1)
        _put_u16(donor, 0x2810 + 2 * i, w)
        _put_u16(target, 0x2A10 + 2 * i, w)

    rom_dir = tmp_path / "rom-images"
    (rom_dir / "DONOR").mkdir(parents=True)
    (rom_dir / "LITE").mkdir(parents=True)
    donor_bin = rom_dir / "DONOR" / "donor.bin"
    target_bin = rom_dir / "LITE" / "lite.bin"
    donor_bin.write_bytes(donor)
    target_bin.write_bytes(target)
    donor_sha = hashlib.sha256(donor).hexdigest()
    target_sha = hashlib.sha256(target).hexdigest()

    (rom_dir / "roms.csv").write_text(
        "path,rom,stage,sha256,note\n"
        f"DONOR/donor.bin,DONOR,active,{donor_sha},donor\n"
        f"LITE/lite.bin,LITE,active,{target_sha},lite\n",
        encoding="utf-8",
    )
    (rom_dir / "homology.toml").write_text(
        "schema_version = 1\n"
        "[analysis]\n"
        "code_start = 0x2000\nwindow_size = 64\nsource_stride = 64\n"
        "target_stride = 2\npage_size = 256\nmin_distinct_bytes = 8\n"
        "max_dominant_fraction = 0.75\n\n"
        "[family.fam_donor]\n"
        'kind = "distinct-code"\n'
        'members = ["DONOR"]\n'
        'canonical = "DONOR"\n'
        'mcu = "SH7058"\n'
        "flash_size = 0x4000\n"
        'software_ids = ["DONOR"]\n'
        "same_address_inheritance = false\n"
        'layouts = { donor = "DONOR" }\n'
        'evidence = "synthetic donor"\n\n'
        "[family.fam_lite]\n"
        'kind = "distinct-code"\n'
        'members = ["LITE"]\n'
        'canonical = "LITE"\n'
        'mcu = "SH7058"\n'
        "flash_size = 0x4000\n"
        'software_ids = ["LITE"]\n'
        "same_address_inheritance = false\n"
        "l0 = false\n"
        'layouts = { lite = "LITE" }\n'
        'evidence = "synthetic non-L0"\n',
        encoding="utf-8",
    )

    # Minimal L0 for donor only (NO l0/lite/ directory!)
    l0_donor = tmp_path / "l0" / "donor"
    l0_donor.mkdir(parents=True)
    (l0_donor / "funcs.csv").write_text(
        "addr,size,is_thunk,is_external\n"
        "00002000,26,false,false\n"
        "00002400,26,false,false\n"
        "00002800,40,false,false\n",
        encoding="utf-8",
    )
    (l0_donor / "function_ranges.csv").write_text(
        "func_addr,start,len\n00002000,00002000,26\n00002400,00002400,26\n00002800,00002800,40\n",
        encoding="utf-8",
    )
    (l0_donor / "manifest.toml").write_text('layout = "donor"\nimage = "DONOR"\n', encoding="utf-8")

    # Minimal kb config
    cfg_dir = tmp_path / "tools" / "kb"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text("[match]\nwords = 12\n", encoding="utf-8")

    layouts = repo.layouts(tmp_path)
    return tmp_path, layouts


def _make_model(
    root: Path, layouts, donor_addr: int, target_addr: int, evidence: list[dict[str, Any]]
):
    meaning = Meaning(kind="tbl", name="test_table")
    donor_sym = Symbol(key=SymbolKey("donor", "tbl", donor_addr), meaning=meaning)
    target_sym = Symbol(
        key=SymbolKey("lite", "tbl", target_addr), meaning=meaning, evidence=evidence
    )
    meaning.symbols["donor"] = donor_sym
    meaning.symbols["lite"] = target_sym
    model = SimpleNamespace(
        root=root,
        layouts=layouts,
        config={"match": {"words": 12}},
        symbols={donor_sym.key: donor_sym, target_sym.key: target_sym},
        meanings=[meaning],
    )
    return model, target_sym


def test_non_l0_layout_metadata_and_gates(tmp_path):
    root, layouts = _build_synthetic_pair(tmp_path)
    assert layouts["donor"].has_l0 is True
    assert layouts["lite"].has_l0 is False

    # compile.functions and sites skip non-L0 without needing l0/lite/
    funcs = kb_compile.functions(layouts, root)
    assert 0x2000 in funcs["donor"]
    assert funcs["lite"] == frozenset()
    assert dict(sites.references("lite", root)) == {}
    assert sites.referenced("lite", root) == frozenset()
    assert sites.bodies("lite", root) == {}

    # rom_homology.anchor_labels excludes non-L0 families
    _, families, _ = rom_homology.load_homology(root / "rom-images" / "homology.toml")
    assert rom_homology.anchor_labels(families) == ("DONOR",)

    # checks.check_l0 passes for lite without l0/lite/, and fails if l0/lite/ exists
    assert checks.check_l0(root, only={"lite"}) == []
    (root / "l0" / "lite").mkdir(parents=True)
    failures = checks.check_l0(root, only={"lite"})
    assert len(failures) == 1
    assert "l0 = false" in failures[0].message

    # graph.structure_rows marks non-L0 layout cleanly
    model, _ = _make_model(root, layouts, 0x1000, 0x1200, [])
    nodes, _ = graph.structure_rows(model, root)
    by_key = {row["key"]: row for row in nodes["Layout"]}
    assert by_key["lite"]["has_l0"] is False
    assert by_key["lite"]["l0"] == ""
    assert by_key["donor"]["has_l0"] is True
    assert len(cast("str", by_key["donor"]["l0"])) == 64

    # graph.at_rows skips non-L0 symbols
    at = graph.at_rows(model)
    assert all(not row["from"].startswith("lite-") for row in at["Location"])


def test_bin_reader_direct_bsr_and_mutations(tmp_path):
    root, layouts = _build_synthetic_pair(tmp_path)
    item = {
        "kind": "bin-reader",
        "supports": "homology",
        "at": "lite:00002204",
        "to": "donor:00002004",
        "value": {
            "reader": "00002200",
            "pool": "00002240",
            "words": 13,
            "call": "00002208",
            "wrapper": "00002340",
        },
    }
    model, sym = _make_model(root, layouts, 0x1000, 0x1200, [item])
    assert match.verify(model, sym, item) is None
    assert match.touching(model, sym) == [0x2204]

    # Wrong symbol address -> rejected
    bad_model, bad_sym = _make_model(root, layouts, 0x1000, 0x1204, [item])
    assert "not 00001204" in (match.verify(bad_model, bad_sym, item) or "")

    # Wrong pool address -> rejected
    bad_pool = {**item, "value": {**item["value"], "pool": "00002244"}}
    assert "reads pool 00002240" in (match.verify(model, sym, bad_pool) or "")

    # Non-mov.l instruction -> rejected
    bad_site = {**item, "at": "lite:00002206"}
    assert "not a 32-bit PC-relative pool load" in (match.verify(model, sym, bad_site) or "")

    # Wrong wrapper target -> rejected
    bad_wrap = {**item, "value": {**item["value"], "wrapper": "00002342"}}
    assert "resolves to 00002340" in (match.verify(model, sym, bad_wrap) or "")

    # Overstated masked homology length -> rejected
    bad_words = {**item, "value": {**item["value"], "words": 20}}
    assert "fewer than 20" in (match.verify(model, sym, bad_words) or "")


def test_bin_reader_offset_and_jsr_wrapper(tmp_path):
    root, layouts = _build_synthetic_pair(tmp_path)
    item = {
        "kind": "bin-reader",
        "supports": "homology",
        "at": "lite:00002604",
        "to": "donor:00002404",
        "value": {
            "reader": "00002600",
            "pool": "00002640",
            "offset": 0x10,
            "words": 13,
            "call": "0000260a",
            "wrapper": "00002360",
        },
    }
    model, sym = _make_model(root, layouts, 0x1060, 0x1260, [item])
    assert match.verify(model, sym, item) is None

    # Wrong jsr wrapper -> rejected
    bad_wrap = {**item, "value": {**item["value"], "wrapper": "00002364"}}
    assert "resolves to 00002360" in (match.verify(model, sym, bad_wrap) or "")

    # Wrong offset -> rejected
    bad_off = {**item, "value": {**item["value"], "offset": 0x12}}
    assert "not 00001260" in (match.verify(model, sym, bad_off) or "")


def test_bin_reader_explicit_anchor_register_reallocation(tmp_path):
    root, layouts = _build_synthetic_pair(tmp_path)
    item = {
        "kind": "bin-reader",
        "supports": "homology",
        "at": "lite:00002a04",
        "to": "donor:00002804",
        "value": {
            "reader": "00002a00",
            "pool": "00002a60",
            "words": 12,
            "anchor": "00002a10",
            "donor_anchor": "00002810",
        },
    }
    model, sym = _make_model(root, layouts, 0x1100, 0x1300, [item])
    assert match.verify(model, sym, item) is None

    # Without anchor, register mismatch (r12 vs r14) fails
    no_anchor = {
        **item,
        "value": {"reader": "00002a00", "pool": "00002a60", "words": 12},
    }
    assert "register mismatch" in (match.verify(model, sym, no_anchor) or "")

    # Anchor in a different donor L0 function fails
    bad_anchor = {
        **item,
        "value": {**item["value"], "donor_anchor": "00002004"},
    }
    assert "does not share an L0 function" in (match.verify(model, sym, bad_anchor) or "")


def test_byte_identical_non_l0_function_against_l0_donor(tmp_path):
    root, layouts = _build_synthetic_pair(tmp_path)
    donor_bin = root / "rom-images" / "DONOR" / "donor.bin"
    target_bin = root / "rom-images" / "LITE" / "lite.bin"
    fn_bytes = bytes.fromhex("2f864f22600370016103301c4f26000b68f60009")
    for path, addr in ((donor_bin, 0x3000), (target_bin, 0x3100)):
        buf = bytearray(path.read_bytes())
        buf[addr : addr + len(fn_bytes)] = fn_bytes
        path.write_bytes(buf)
    digest = hashlib.sha256(fn_bytes).hexdigest()
    (root / "l0" / "donor" / "function_signatures.csv").write_text(
        "addr,size,instructions,exact_sha256,mnemonic_sha256,shape_sha256\n"
        f"00003000,{len(fn_bytes)},{len(fn_bytes) // 2},{digest},{digest},{digest}\n",
        encoding="utf-8",
    )
    meaning = Meaning(kind="fn", name="test_fn")
    donor_sym = Symbol(key=SymbolKey("donor", "fn", 0x3000), meaning=meaning)
    item = {
        "kind": "byte-identical",
        "supports": "homology",
        "at": "lite:00003100",
        "to": "donor:00003000",
        "sha256": digest,
    }
    target_sym = Symbol(key=SymbolKey("lite", "fn", 0x3100), meaning=meaning, evidence=[item])
    meaning.symbols["donor"] = donor_sym
    meaning.symbols["lite"] = target_sym
    model = cast(
        "Any",
        SimpleNamespace(
            root=root,
            layouts=layouts,
            config={"match": {"words": 12}},
            symbols={donor_sym.key: donor_sym, target_sym.key: target_sym},
            meanings=[meaning],
        ),
    )
    assert match.verify(model, target_sym, item) is None

    # Mutate 1 byte in target binary -> rejected
    buf = bytearray(target_bin.read_bytes())
    buf[0x3104] ^= 0x01
    target_bin.write_bytes(buf)
    match.reset_indexes()
    assert "differ from sha256" in (match.verify(model, target_sym, item) or "")


def test_masked_match_non_l0_function_against_l0_donor(tmp_path):
    root, layouts = _build_synthetic_pair(tmp_path)
    donor_bin = root / "rom-images" / "DONOR" / "donor.bin"
    target_bin = root / "rom-images" / "LITE" / "lite.bin"
    # Donor 0x2000 and target 0x2200 have 13 masked-identical instructions (26 bytes)
    # with different literal-pool / branch displacements and an extra trailing bitmask word.
    donor_buf = bytearray(donor_bin.read_bytes())
    target_buf = bytearray(target_bin.read_bytes())
    _put_u16(donor_buf, 0x201A, 0xC808)  # tst #0x08, r0
    _put_u16(target_buf, 0x221A, 0xC804)  # tst #0x04, r0
    donor_bin.write_bytes(donor_buf)
    target_bin.write_bytes(target_buf)
    (root / "rom-images" / "roms.csv").write_text(
        "path,rom,stage,sha256,note\n"
        f"DONOR/donor.bin,DONOR,active,{hashlib.sha256(donor_buf).hexdigest()},donor\n"
        f"LITE/lite.bin,LITE,active,{hashlib.sha256(target_buf).hexdigest()},lite\n",
        encoding="utf-8",
    )
    fn_size = 28
    donor_digest = hashlib.sha256(donor_buf[0x2000 : 0x2000 + fn_size]).hexdigest()
    target_digest = hashlib.sha256(target_buf[0x2200 : 0x2200 + fn_size]).hexdigest()
    assert donor_digest != target_digest
    (root / "l0" / "donor" / "function_signatures.csv").write_text(
        "addr,size,instructions,exact_sha256,mnemonic_sha256,shape_sha256\n"
        f"00002000,{fn_size},{fn_size // 2},{donor_digest},{donor_digest},{donor_digest}\n",
        encoding="utf-8",
    )
    meaning = Meaning(kind="fn", name="test_masked_fn")
    donor_sym = Symbol(key=SymbolKey("donor", "fn", 0x2000), meaning=meaning)
    item = {
        "kind": "masked-match",
        "supports": "homology",
        "at": "lite:00002200",
        "to": "donor:00002000",
        "count": 1,
        "value": 12,
        "sha256": target_digest,
    }
    target_sym = Symbol(key=SymbolKey("lite", "fn", 0x2200), meaning=meaning, evidence=[item])
    meaning.symbols["donor"] = donor_sym
    meaning.symbols["lite"] = target_sym
    model = cast(
        "Any",
        SimpleNamespace(
            root=root,
            layouts=layouts,
            config={"match": {"words": 12}},
            symbols={donor_sym.key: donor_sym, target_sym.key: target_sym},
            meanings=[meaning],
        ),
    )
    match.reset_indexes()
    assert match.verify(model, target_sym, item) is None

    # Mutate trailing bitmask outside the 12-word prefix -> rejected by sha256
    target_buf[0x221B] ^= 0x01
    target_bin.write_bytes(target_buf)
    match.reset_indexes()
    assert "differ from sha256" in (match.verify(model, target_sym, item) or "")

    # Restore trailing bitmask, mutate one instruction in 12-word prefix -> rejected by mask
    target_buf[0x221B] ^= 0x01
    target_buf[0x220E] ^= 0x01
    target_bin.write_bytes(target_buf)
    match.reset_indexes()
    assert "masked words" in (match.verify(model, target_sym, item) or "")


def test_shape_masked_bin_reader_and_non_l0_function(tmp_path):
    root, layouts = _build_synthetic_pair(tmp_path)
    # 0x2a04 (r12) vs 0x2804 (r14) fails strict bin-reader without anchor,
    # but verifies cleanly with shape = True (register-invariant SH-2E opcode shape).
    shape_item = {
        "kind": "bin-reader",
        "supports": "homology",
        "at": "lite:00002a04",
        "to": "donor:00002804",
        "value": {
            "reader": "00002a00",
            "pool": "00002a60",
            "words": 12,
            "shape": True,
        },
    }
    model, sym = _make_model(root, layouts, 0x1100, 0x1300, [shape_item])
    assert match.verify(model, sym, shape_item) is None

    # Non-L0 function masked-match with shape=True, offset=2, and distinct size=30
    donor_bin = root / "rom-images" / "DONOR" / "donor.bin"
    target_bin = root / "rom-images" / "LITE" / "lite.bin"
    donor_buf = bytearray(donor_bin.read_bytes())
    target_buf = bytearray(target_bin.read_bytes())
    # Swap destination register in target at 0x2204 (d4xx -> d5xx) and extend size by 2 bytes
    w = int.from_bytes(target_buf[0x2204:0x2206], "big")
    _put_u16(target_buf, 0x2204, (w & 0xF0FF) | 0x0500)
    _put_u16(donor_buf, 0x201A, 0xC808)
    _put_u16(target_buf, 0x221A, 0xC801)
    _put_u16(target_buf, 0x221C, 0xC97F)
    donor_bin.write_bytes(donor_buf)
    target_bin.write_bytes(target_buf)
    (root / "rom-images" / "roms.csv").write_text(
        "path,rom,stage,sha256,note\n"
        f"DONOR/donor.bin,DONOR,active,{hashlib.sha256(donor_buf).hexdigest()},donor\n"
        f"LITE/lite.bin,LITE,active,{hashlib.sha256(target_buf).hexdigest()},lite\n",
        encoding="utf-8",
    )
    donor_digest = hashlib.sha256(donor_buf[0x2000:0x201C]).hexdigest()
    target_digest = hashlib.sha256(target_buf[0x2200:0x221E]).hexdigest()
    (root / "l0" / "donor" / "function_signatures.csv").write_text(
        "addr,size,instructions,exact_sha256,mnemonic_sha256,shape_sha256\n"
        f"00002000,28,14,{donor_digest},{donor_digest},{donor_digest}\n",
        encoding="utf-8",
    )
    meaning = Meaning(kind="fn", name="test_shape_fn")
    donor_sym = Symbol(key=SymbolKey("donor", "fn", 0x2000), meaning=meaning)
    fn_item = {
        "kind": "masked-match",
        "supports": "homology",
        "at": "lite:00002200",
        "to": "donor:00002000",
        "count": 1,
        "value": {"words": 12, "shape": True, "size": 30, "offset": 2},
        "sha256": target_digest,
    }
    target_sym = Symbol(key=SymbolKey("lite", "fn", 0x2200), meaning=meaning, evidence=[fn_item])
    meaning.symbols["donor"] = donor_sym
    meaning.symbols["lite"] = target_sym
    fn_model = cast(
        "Any",
        SimpleNamespace(
            root=root,
            layouts=layouts,
            config={"match": {"words": 12}},
            symbols={donor_sym.key: donor_sym, target_sym.key: target_sym},
            meanings=[meaning],
        ),
    )
    match.reset_indexes()
    assert match.verify(fn_model, target_sym, fn_item) is None

    # Size override without sha256 -> rejected
    no_sha = {k: v for k, v in fn_item.items() if k != "sha256"}
    assert "requires sha256" in (match.verify(fn_model, target_sym, no_sha) or "")
