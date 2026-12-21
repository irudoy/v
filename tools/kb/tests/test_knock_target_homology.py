"""Bind target raw-threshold role homology to exact stock operands and owners.

Static checks preserve target execution, full arithmetic/ABI equivalence,
engineering scale and physical channel identity as unestablished claims.
"""

import hashlib
import re
from dataclasses import replace
from typing import Any

import pytest
from kb.model import SymbolKey

from kb import compile as kb_compile
from kb import derive, repo, sh2

THIS_TEST = "tools/kb/tests/test_knock_target_homology.py"
OWNER_TEST = "test_knock_target_homology_owner_contract"
ROM_TEST = "test_knock_target_homology_exact_registered_rom_contract"
TABLE = "knock_slice_threshold/tbl"
HOME = SymbolKey("7mfk", "tbl", 0x1108E)
TARGET_AXIS = (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 464, 504, 544)
HOME_AXIS = tuple(range(32, 513, 32))
TARGET_TABLE_SHA = "5c241044326c80409a97eb5b5cc9cf9ed571b21730cc3ce54367abc6034d2544"
IMAGES = {
    "JK08A": (
        "7mfk",
        "23710-JK08A/1JK08A-20260726-stock.bin",
        0x100000,
        "ab60f18793fb121e4f55f626246117a6c69d9a900c0307ab1f4fc5f6ac718b23",
        "1JK08A00000",
    ),
    "1ND0A": (
        "1nd",
        "23710-1ND0A/11ND0A-20260715-stock.bin",
        0x180000,
        "650d3d3d5f1fdefdb310820a990d6e1a49baa1e072e51ee0019c0b69fd6da978",
        "11ND0A00000",
    ),
    "1ND3B": (
        "1nd",
        "23710-1ND3B/11ND3B-20260715-stock.bin",
        0x180000,
        "0e428cff9e601db74b380ae2e05d3c4ec0ff31313eb7d70aa3badd49a232ec7e",
        "11ND3B00000",
    ),
    "JU66B": (
        "1nd",
        "23710-JU66B/1JU66B-20261129-stock.bin",
        0x180000,
        "c83f93a30860d15289595c400490155a6de3b5f984556cf94017598e83021735",
        "1JU66B00000",
    ),
    "1ME3B": (
        "1me3b",
        "23710-1ME3B/11ME3B-20260825-stock.bin",
        0x180000,
        "f905b78901b4ca96002a31c2fca8f1cd00dee57b02bea1921a341caa6db2a6f3",
        "11ME3B00000",
    ),
}
CONTRACTS: dict[str, dict[str, Any]] = {
    "7mfk": {
        "table": 0x1108E,
        "axis": 0x15340,
        "mode": 0x8B3D,
        "mode_value": 0x82,
        "code": (
            0x49FFC,
            0x4A04A,
            "e32b801d6090a980735d7fbc8767b3930b6ef69bcb0bdcd0e3187c661fed5225",
        ),
        "pools": (
            0x4A1FC,
            0x4A218,
            "d2903e51955ccf1a9fbf6a3a6350c188eb868518005b750867d7be548c7a68ad",
        ),
        "table_sha": "9a02dafbc2c70c55005cd7dde3f169314d6f2516e1140f944dbbe7dd466bb7f6",
        "loads": (
            (0x4A000, 6, 0x4A1FC, 0x8B3D),
            (0x4A00A, 2, 0x4A200, 0xFFFF1FF4),
            (0x4A014, 4, 0x4A204, 0x1108E),
            (0x4A01A, 6, 0x4A208, 0xFFFF11D4),
            (0x4A020, 5, 0x4A20C, 0x15340),
            (0x4A02A, 2, 0x4A210, 0x264F8),
            (0x4A030, 5, 0x4A214, 0xFFFF2144),
        ),
        "call": 0x4A02C,
        "call_register": 2,
        "delay": 0x667D,
        "coordinate_load": 0x4A024,
        "coordinate_base": 6,
        "output_store": 0x4A03A,
        "output_base": 5,
        "caller_call": 0x4A2EE,
    },
    "1nd": {
        "table": 0x122C8,
        "axis": 0x16BC2,
        "mode": 0x8A2B,
        "mode_value": 0xBA,
        "code": (
            0x6E854,
            0x6E8A0,
            "35767de52abdedb6d70f2391fda1026e60b897a482228a11d46eea9672dca2f6",
        ),
        "pools": (
            0x6EA8C,
            0x6EAA8,
            "30770d929c7c9a28a62aa46878744bace087ec132a0882063712d7d96c9e4d7d",
        ),
        "table_sha": TARGET_TABLE_SHA,
        "loads": (
            (0x6E858, 6, 0x6EA8C, 0x8A2B),
            (0x6E862, 6, 0x6EA90, 0xFFFE8FDC),
            (0x6E86C, 1, 0x6EA94, 0xFFFE81CC),
            (0x6E87E, 4, 0x6EA98, 0x122C8),
            (0x6E884, 5, 0x6EA9C, 0x16BC2),
            (0x6E888, 7, 0x6EAA0, 0x2893C),
            (0x6E894, 2, 0x6EAA4, 0xFFFE9138),
        ),
        "call": 0x6E88C,
        "call_register": 7,
        "delay": 0x666D,
        "coordinate_load": 0x6E882,
        "coordinate_base": 1,
        "output_store": 0x6E89E,
        "output_base": 2,
        "caller_call": 0x6ED2A,
        "caller": 0x6EA18,
        "cmp": 0x6ED64,
        "coordinate": 0xFFFE81EE,
        "output": 0xFFFE9138,
    },
    "1me3b": {
        "table": 0x11DFC,
        "axis": 0x16C46,
        "mode": 0x8A7C,
        "mode_value": 0xBA,
        "code": (
            0x7275C,
            0x727A8,
            "f4c9d31b1a7b572d89318ab5bf4abdd71f965eda775a2e7ddb467fab42923dfa",
        ),
        "pools": (
            0x72994,
            0x729B0,
            "308a65fbefaddce6f556799e7470207a2745d0c2ceb0c814e81c7192bd38cee2",
        ),
        "table_sha": TARGET_TABLE_SHA,
        "loads": (
            (0x72760, 6, 0x72994, 0x8A7C),
            (0x7276A, 6, 0x72998, 0xFFFE8F98),
            (0x72774, 1, 0x7299C, 0xFFFE81B4),
            (0x72786, 4, 0x729A0, 0x11DFC),
            (0x7278C, 5, 0x729A4, 0x16C46),
            (0x72790, 7, 0x729A8, 0x2AF88),
            (0x7279C, 2, 0x729AC, 0xFFFE9100),
        ),
        "call": 0x72794,
        "call_register": 7,
        "delay": 0x666D,
        "coordinate_load": 0x7278A,
        "coordinate_base": 1,
        "output_store": 0x727A6,
        "output_base": 2,
        "caller_call": 0x72C32,
        "caller": 0x72920,
        "cmp": 0x72C6C,
        "coordinate": 0xFFFE81D6,
        "output": 0xFFFE9100,
    },
}
COMPARISONS = {
    "1nd": (
        (0x6ED4A, 8, 0x6ED98, 0xFFFE91CC),
        (0x6ED52, 2, 0x6ED9C, 0xFFFE9138),
        (0x6ED68, 0, 0x6EDA4, 0xFFFE94DE),
        0x6ED50,
        0x6ED58,
        0x6ED5A,
        0x6ED6E,
        0x6EDA8,
    ),
    "1me3b": (
        (0x72C52, 8, 0x72CA0, 0xFFFE9194),
        (0x72C5A, 2, 0x72CA4, 0xFFFE9100),
        (0x72C70, 0, 0x72CAC, 0xFFFE94AF),
        0x72C58,
        0x72C60,
        0x72C62,
        0x72C76,
        0x72CB0,
    ),
}


def _word(data, address, size=2):
    assert 0 <= address <= len(data) - size
    return int.from_bytes(data[address : address + size], "big")


def _movl(data, pc, register, pool, operand):
    opcode = _word(data, pc)
    assert opcode >> 12 == 0xD and (opcode >> 8) & 15 == register
    assert ((pc + 4) & ~3) + 4 * (opcode & 255) == pool
    assert sh2.decode(opcode, pc).value == ("pool", pool, 4)
    assert _word(data, pool, 4) == operand


def _image_identity(data, rom):
    _, _, size, digest, calibration_id = IMAGES[rom]
    assert len(data) == size and hashlib.sha256(data).hexdigest() == digest
    assert data[0x8204:0x820F] == calibration_id.encode("ascii")


@pytest.fixture(scope="module")
def stock_images():
    catalog = repo.images()
    assert set(repo.layout("1nd").images) == {"1ND0A", "1ND3B", "JU66B"}
    assert repo.layout("1me3b").images == ("1ME3B",)
    images = {}
    for rom, (layout_id, path, _, digest, _) in IMAGES.items():
        layout = repo.layout(layout_id)
        assert rom in layout.images
        assert catalog[rom].path == repo.ROOT / "rom-images" / path
        assert catalog[rom].sha256 == digest
        images[rom] = derive.image_bytes(replace(layout, image=rom))
        _image_identity(images[rom], rom)
    return images


def verify_target_rom_role(data, layout):
    """Static operand/width/shape contract; no guest execution or host model."""
    contract = CONTRACTS[layout]
    for start, end, digest in (contract["code"], contract["pools"]):
        assert hashlib.sha256(data[start:end]).hexdigest() == digest
    for load in contract["loads"]:
        _movl(data, *load)
    assert data[contract["mode"]] == contract["mode_value"]
    knots = tuple(_word(data, contract["axis"] + 2 * i) for i in range(16))
    assert knots == (HOME_AXIS if layout == "7mfk" else TARGET_AXIS)
    table = contract["table"]
    assert hashlib.sha256(data[table : table + 192]).hexdigest() == contract["table_sha"]
    assert _word(data, table + 192) == 0
    start, end, _ = contract["code"]
    calls = [pc for pc in range(start, end, 2) if sh2.decode(_word(data, pc), pc).flow == "call"]
    assert calls == [contract["call"]]
    assert _word(data, contract["call"]) == 0x400B | contract["call_register"] << 8
    assert _word(data, contract["call"] + 2) == contract["delay"]
    assert sh2.decode(
        _word(data, contract["coordinate_load"]), contract["coordinate_load"]
    ).access == (sh2.Access(contract["coordinate_base"], 0, 2, "load", True))
    assert sh2.decode(_word(data, contract["output_store"]), contract["output_store"]).access == (
        sh2.Access(contract["output_base"], 0, 2, "store", True)
    )
    caller_pc = contract["caller_call"]
    caller_call = sh2.decode(_word(data, caller_pc), caller_pc)
    assert caller_call.flow == "call" and caller_call.delayed and caller_call.target == start
    assert _word(data, caller_pc + 2) == 0x0009
    if layout in COMPARISONS:
        (
            metric_pool,
            threshold_pool,
            status_pool,
            metric_pc,
            threshold_pc,
            bias_pc,
            clear_pc,
            set_pc,
        ) = COMPARISONS[layout]
        for load in (metric_pool, threshold_pool, status_pool):
            _movl(data, *load)
        assert sh2.decode(_word(data, metric_pc), metric_pc).access == sh2.Access(
            8, 0, 4, "load", True
        )
        assert sh2.decode(_word(data, threshold_pc), threshold_pc).access == sh2.Access(
            2, 0, 2, "load", True
        )
        assert [_word(data, pc) for pc in range(bias_pc, bias_pc + 12, 2)] == [
            0xE780,
            0x4718,
            0x699D,
            0x4728,
            0x397C,
            0x3596,
        ]
        assert _word(data, clear_pc) == 0xCDEF and _word(data, set_pc) == 0xCF10
    if layout == "1me3b":
        # Bind the documented implementation difference without asserting a
        # rounding theorem, executed target result or full FPU-state contract.
        assert hashlib.sha256(data[0x2AF88:0x2B0D2]).hexdigest() == (
            "9eb0acccad16f1473290b843f9d24bd82f2587623ae87cbe5955331060a59490"
        )
        assert _word(data, 0x2B088) == 0xF103  # FDIV FR0,FR1
        assert _word(data, 0x2B0A8) == _word(data, 0x2B0BE) == 0xF13D  # FTRC FR1,FPUL
        assert _word(data, 0x2B0CE) == 0x000B and _word(data, 0x2B0D0) == 0x6041


def test_knock_target_homology_exact_registered_rom_contract(stock_images):
    for rom, data in stock_images.items():
        _image_identity(data, rom)
        verify_target_rom_role(data, IMAGES[rom][0])
    assert stock_images["1ND0A"][0x122C8:0x12388] == stock_images["1ND3B"][0x122C8:0x12388]
    assert stock_images["1ND0A"][0x122C8:0x12388] == stock_images["1ME3B"][0x11DFC:0x11EBC]
    assert TARGET_AXIS[:13] == HOME_AXIS[:13] and TARGET_AXIS[13:] != HOME_AXIS[13:]


def _owner_contract(symbol, layout):
    contract = CONTRACTS[layout]
    assert symbol.key == SymbolKey(layout, "tbl", contract["table"])
    assert symbol.meaning.key == TABLE
    assert (
        symbol.value("access"),
        symbol.value("storage"),
        symbol.value("cols"),
        symbol.value("rows"),
    ) == ("direct-row-major", "uint16", 16, 6)
    [item] = [e for e in symbol.evidence if e["kind"] == "l0" and e.get("supports") == "homology"]
    table_load = contract["loads"][3]
    assert item["at"] == f"{layout}:{table_load[0]:08x}"
    assert item["to"] == "7mfk:0001108e"
    note = " ".join(item["note"].split())
    for address in (
        contract["table"],
        table_load[0],
        table_load[2],
        contract["code"][0],
        contract["axis"],
        contract["coordinate"],
        contract["output"],
        contract["caller"],
        contract["cmp"],
    ):
        assert f"{address:08x}" in note
    for phrase in (
        "32*(c-1)",
        "2*(c-1)",
        "unsigned word axis",
        "raw word",
        "ordinal 0 of 1",
        "uint32 metric",
        "0x80000000 + uint16(threshold)",
        "strict CMP/HI",
        "raw threshold-role homology",
        "7mfk:0001108e",
        "464,504,544",
    ):
        assert phrase in note
    assert "torque" not in note.lower()
    assert not re.search(r"\bequivalent\b", note.lower())
    assert note.endswith(
        "Target execution, full arithmetic and ABI equivalence, "
        "engineering scale and physical channel identity remain unestablished."
    )
    if layout == "1nd":
        assert all(rom in note for rom in ("1ND0A", "1ND3B"))
        assert "448,480,512" in note
    else:
        assert "1ME3B" in note and "FLOAT/FMUL/FDIV/FTRC" in note
        assert "sign-extended zero-fraction return" in note
    assert {(THIS_TEST, OWNER_TEST), (THIS_TEST, ROM_TEST)} <= {
        (e.get("path"), e.get("key")) for e in symbol.evidence if e["kind"] == "test"
    }


def test_knock_target_homology_owner_contract():
    model = kb_compile.cached(repo.ROOT)
    owner = model.meaning_of(HOME)
    assert owner is not None
    assert owner.key == TABLE
    assert owner.symbols["7mfk"].key == HOME
    for layout in ("1nd", "1me3b"):
        _owner_contract(owner.symbols[layout], layout)
