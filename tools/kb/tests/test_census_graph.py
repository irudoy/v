"""Unit tests for the native KB census graph builder."""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import io
from typing import TYPE_CHECKING

import pytest
from kb.model import Builder
from kb.repo import KbError

from kb import census_graph, repo
from kb import compile as kb_compile

if TYPE_CHECKING:
    from pathlib import Path


def _write_csv(path: Path, header: tuple[str, ...], rows: list[tuple[object, ...]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")


def _synthetic_layout_model(tmp_path: Path, *, manual_addr: int = 0x10200):
    """Build a tiny self-contained layout with one explicit 1D interp, one manual table,
    and one exact-code sibling image."""
    image = bytearray(0x20000)
    # Table at 0x00010000: 4 uint8 points [10, 20, 30, 40].
    image[0x10000:0x10004] = bytes([10, 20, 30, 40])
    # Axis at 0x00010100: 4 uint8 points [1, 2, 3, 4].
    image[0x10100:0x10104] = bytes([1, 2, 3, 4])
    # Manual table at 0x00010200: 2x2 uint8 [5, 6, 7, 8].
    image[0x10200:0x10204] = bytes([5, 6, 7, 8])
    sibling = bytearray(image)
    sibling[0x10000:0x10004] = bytes([11, 21, 31, 41])

    img_dir = tmp_path / "rom-images" / "SYN"
    img_dir.mkdir(parents=True)
    p1 = img_dir / "SYN1A.bin"
    p2 = img_dir / "SYN1B.bin"
    p1.write_bytes(bytes(image))
    p2.write_bytes(bytes(sibling))

    _write_csv(
        tmp_path / "rom-images" / "roms.csv",
        ("path", "rom", "stage", "sha256", "note"),
        [
            ("SYN/SYN1A.bin", "SYN1A", "active", hashlib.sha256(bytes(image)).hexdigest(), ""),
            ("SYN/SYN1B.bin", "SYN1B", "active", hashlib.sha256(bytes(sibling)).hexdigest(), ""),
        ],
    )
    (tmp_path / "rom-images" / "homology.toml").write_text(
        '[family.syn]\nkind = "exact-code"\nmcu = "SH7058"\n'
        'members = ["SYN1A", "SYN1B"]\ncanonical = "SYN1A"\n'
        "same_address_inheritance = true\n"
        'exact_ranges = ["0x000000:0x008000"]\nevidence = "fixture"\n'
        'layouts = { syn = "SYN1A" }\n',
        encoding="utf-8",
    )
    (tmp_path / "tools" / "kb").mkdir(parents=True)
    (tmp_path / repo.CONFIG).write_text(
        '[mcu.SH7058]\nfn = ["00000000", "00100000"]\ntbl = ["00000000", "00100000"]\n'
        'axis = ["00000000", "00100000"]\nram = ["ffff0000", "ffffffff"]\n'
        '[l0.census.syn]\ninterp = "defs/registries/SYN1A.interp.csv"\n',
        encoding="utf-8",
    )
    _write_csv(
        tmp_path / "l0" / "syn" / "funcs.csv",
        ("addr", "size", "is_thunk", "is_external"),
        [
            ("00020000", "16", "false", "false"),
            ("00020010", "16", "false", "false"),
            ("00030000", "32", "false", "false"),
        ],
    )
    _write_csv(
        tmp_path / "l0" / "syn" / "accessors.20000.csv",
        (
            "kernel",
            "wrapper",
            "slot",
            "accessor",
            "callsite",
            "func",
            "bt_r4",
            "bt_r5",
            "bt_r6",
            "df_r4",
            "df_r5",
            "df_r6",
            "df_r7",
            "k4",
            "k5",
            "k6",
            "k7",
            "verdict",
            "branch",
        ),
        [
            (
                "00020000",
                "00020010",
                "r4",
                "00030000",
                "00030004",
                "FUN_00030000",
                "00010000",
                "00010100",
                "",
                "00010000",
                "00010100",
                "",
                "",
                "pool",
                "pool",
                "none",
                "none",
                "agree",
                "",
            )
        ],
    )

    config = repo.config(tmp_path)
    layouts = repo.layouts(tmp_path)
    b = Builder(
        layouts,
        kb_compile.spaces(config),
        {"syn": frozenset({0x20000, 0x20010, 0x30000})},
        {},
        config=config,
    )
    kernel = b.symbol("syn", "fn", 0x20000, "fixture")
    b.name(kernel, "syn_kernel", "file", "fixture")
    wrapper = b.symbol("syn", "fn", 0x20010, "fixture")
    b.name(wrapper, "syn_wrapper", "file", "fixture")
    b.props(
        wrapper,
        {
            "interp": {
                "access": "explicit",
                "kernel": kernel,
                "cols": 4,
                "storage": "uint8",
                "x_storage": "uint8",
            }
        },
        "fixture",
    )
    manual = b.symbol("syn", "tbl", manual_addr, "fixture")
    b.name(manual, "syn_manual_tbl", "file", "fixture")
    b.props(
        manual,
        {"access": "direct-indexed", "cols": 2, "rows": 2, "storage": "uint8"},
        "fixture",
    )
    # Unsupported int8 manual table must be ignored cleanly rather than failing.
    int8_tbl = b.symbol("syn", "tbl", 0x10300, "fixture")
    b.name(int8_tbl, "syn_int8_tbl", "file", "fixture")
    b.props(
        int8_tbl,
        {"access": "direct-indexed", "cols": 2, "storage": "int8"},
        "fixture",
    )
    model = b.finish()
    model.root = tmp_path
    model.functions = {"syn": frozenset({0x20000, 0x20010, 0x30000})}
    return model


def test_build_layout_census_characterizes_explicit_and_manual_tables(tmp_path: Path) -> None:
    model = _synthetic_layout_model(tmp_path)
    rows = census_graph.build_layout_rows(model, model.layouts["syn"], tmp_path)
    assert rows is not None

    assert {(row["addr"], row["role"]) for row in rows.interps} == {
        ("00020000", "kernel"),
        ("00020010", "wrapper"),
    }
    # Non-7mfk layouts characterize their canonical layout image; 7mfk expands all siblings.
    by_rom_map = {(row["rom"], row["addr"]): row for row in rows.maps}
    assert ("SYN1A", "00010000") in by_rom_map
    assert ("SYN1B", "00010000") not in by_rom_map
    assert ("SYN1A", "00010200") in by_rom_map
    assert ("SYN1A", "00010300") not in by_rom_map

    assert by_rom_map[("SYN1A", "00010000")]["vmin"] == 10
    assert by_rom_map[("SYN1A", "00010000")]["vmax"] == 40
    assert by_rom_map[("SYN1A", "00010200")]["family"] == "direct-indexed"
    assert by_rom_map[("SYN1A", "00010200")]["dims"] == 2
    assert {(row["rom"], row["addr"]) for row in rows.axes} == {("SYN1A", "00010100")}
    assert len(rows.accesses) == 1
    assert len(rows.axis_x) == 1
    assert len(rows.via) == 1

    layout_7mfk = dataclasses.replace(model.layouts["syn"], id="7mfk", images=("SYN1B", "SYN1A"))
    assert census_graph.target_roms(layout_7mfk) == ("SYN1A", "SYN1B")


def test_census_rejects_extra_undeclared_accessor_file(tmp_path: Path) -> None:
    model = _synthetic_layout_model(tmp_path)
    _write_csv(
        tmp_path / "l0" / "syn" / "accessors.20999.csv",
        ("kernel", "wrapper"),
        [],
    )
    with pytest.raises(KbError, match="censuses outside the declared interp entries"):
        census_graph.build_layout_rows(model, model.layouts["syn"], tmp_path)


def test_census_validates_entry_geometry_invariants() -> None:
    bad_entries = [
        {
            "family": "unknown",
            "kernel": "00020000",
            "wrapper": "00020010",
            "width": "4",
            "height": "",
            "step": "",
            "storagetype": "uint8",
            "axistype_x": "uint8",
            "axistype_y": "",
        },
        {
            "family": "explicit",
            "kernel": "00020000",
            "wrapper": "00020010",
            "width": "4",
            "height": "4",
            "step": "",
            "storagetype": "uint8",
            "axistype_x": "uint8",
            "axistype_y": "",
        },
        {
            "family": "implicit",
            "kernel": "00020000",
            "wrapper": "00020010",
            "width": "4",
            "height": "",
            "step": "",
            "storagetype": "",
            "axistype_x": "",
            "axistype_y": "",
        },
    ]
    for entry in bad_entries:
        with pytest.raises(KbError):
            census_graph._validate_entry("syn", entry)


def test_manual_table_does_not_inherit_access_onto_non_home_layout(tmp_path: Path) -> None:
    # Verify census takes precedence if a manual table shares a census address.
    model = _synthetic_layout_model(tmp_path, manual_addr=0x10000)
    rows = census_graph.build_layout_rows(model, model.layouts["syn"], tmp_path)
    assert rows is not None
    syn1a_maps = [row for row in rows.maps if row["rom"] == "SYN1A" and row["addr"] == "00010000"]
    assert len(syn1a_maps) == 1
    assert syn1a_maps[0]["family"] == "explicit"
