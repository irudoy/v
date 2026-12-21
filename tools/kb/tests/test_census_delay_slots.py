"""Census argument values, their delay slots and their provenance.

`tools/ghidra/ResolveAccessors.java` evaluates the symbolic fallback (`sp`),
the copy match (`copy`) and the backtrack baseline (`bt_r4`..`bt_r6`) of such
a register after the slot. A slot that loads a constant or a literal fixes the
value; an extension bounds it. Any other write in the slot leaves the register
without a fallback value.
Program RAM contents do not fix an argument, and a path-global fallback
does not fix a selector's individual incoming edge or arithmetic over a merge.
"""

import csv

import pytest

from kb import derive, l0, repo, sh2, sites

LAYOUTS = tuple(sorted(lid for lid, lay in repo.layouts().items() if repo.has_l0(lay)))


def census_rows(layout):
    base = repo.ROOT / repo.L0 / layout
    for kernel in l0.census(layout).kernels:
        with (base / l0.Census.file(kernel)).open(newline="", encoding="utf-8") as source:
            yield from csv.DictReader(source)


def produced(slot, data):
    """The value that the slot loads from its own operands, or None."""
    if slot.value and slot.value[0] == "const":
        return slot.value[1]
    if slot.value and slot.value[0] == "pool":
        _, pool, size = slot.value
        value = int.from_bytes(data[pool : pool + size], "big")
        return sh2.sext(value, 16) & sh2.MASK if size == 2 else value
    return None


def evaluated(slot):
    """Whether the export gives the slot result a value: mov Rm,Rn, mov #imm,
    a PC-relative load, add #imm, or an extension. A post-increment or
    pre-decrement access also adds to its register, but leaves no value."""
    if not slot.value:
        return False
    kind = slot.value[0]
    return kind in ("const", "pool", "copy", "extu", "exts") or (
        kind == "addi" and slot.word >> 12 == 0x7
    )


def bounded(slot, value):
    if slot.value and slot.value[0] == "extu":
        return value < 1 << slot.value[1]
    if slot.value and slot.value[0] == "exts":
        half = 1 << (slot.value[1] - 1)
        return value < half or value > sh2.MASK - half
    return True


@pytest.mark.parametrize("layout", LAYOUTS)
def test_slot_written_arguments_hold_the_value_after_the_slot(layout):
    data = derive.image_bytes(repo.layout(layout))
    stale = []
    for row in census_rows(layout):
        slot = sites.delay_slot(data, int(row["callsite"], 16), sites.CALL_TRANSFERS)
        if slot is None:
            continue
        value = produced(slot, data)
        for register in sorted(slot.writes & {4, 5, 6, 7}):
            cells = []
            if register < 7 and row[f"bt_r{register}"]:
                cells.append(("bt", int(row[f"bt_r{register}"], 16)))
            if (
                row[f"k{register}"] in ("sp", "copy", "shared_sp", "shared_copy")
                and row[f"df_r{register}"]
            ):
                cells.append((row[f"k{register}"], int(row[f"df_r{register}"], 16)))
            for kind, cell in cells:
                if (
                    (value is not None and cell != value)
                    or not bounded(slot, cell)
                    or (kind == "bt" and value is None)
                    or (kind != "bt" and not evaluated(slot))
                ):
                    stale.append((row["callsite"], register, kind, f"{cell:08x}"))
    assert stale == []


def census_row(layout, callsite):
    return next(row for row in census_rows(layout) if row["callsite"] == callsite)


def test_a_stack_copy_in_the_slot_reaches_the_copied_rom_source():
    # mov r15,r4 in the slot of the call at 00068d3a passes the stack buffer
    # that the copy helper 00022558 fills from 000237ac.
    row = census_row("7mfk", "00068d3a")
    assert (row["df_r4"], row["bt_r4"]) == ("000237ac", "")
    assert row["k4"] in ("copy", "shared_copy")


def test_a_constant_in_the_slot_is_also_the_backtrack_baseline():
    # mov #0,r6 in the slot of the call at 0007383c sets the third argument.
    row = census_row("7mfk", "0007383c")
    assert (row["df_r6"], row["k6"], row["bt_r6"]) == ("00000000", "const", "00000000")


@pytest.mark.parametrize("callsite", ("000aba7a", "000aba98"))
def test_arithmetic_over_a_merge_does_not_use_one_paths_value(callsite):
    # The branch through 000aba56 sets r2 to 15 at 000aba58; 000aba5a sets 0.
    # Both calls pass axis 0000fa7c + 32*r2; the slot at 000aba9a copies it.
    # Neither path fixes one axis for the merged call.
    rows = [row for row in census_rows("1me3b") if row["callsite"] == callsite]
    assert rows
    assert all((row["df_r5"], row["k5"], row["bt_r5"]) == ("", "dyn", "") for row in rows)


def test_a_slot_register_copy_keeps_the_axis_beside_a_clamped_coordinate():
    # The slot at 0005ff60 passes the unchanged axis in r13. The merged clamp
    # followed by +0x8000 belongs to r6 and does not make r5 path-dependent.
    rows = [row for row in census_rows("7mfk") if row["callsite"] == "0005ff5e"]
    assert rows
    assert all(row["df_r5"] == "00015d60" for row in rows)
    assert all(row["k5"] in ("pool", "const", "slice", "phi", "sp", "shared_sp") for row in rows)
    assert all(row["bt_r5"] == "" for row in rows)


def test_an_extension_in_the_slot_does_not_fix_a_merged_coordinate():
    # 0005f5ac selects the b400 load at 0005f5c4. The other paths pass zero
    # from 0005f5b4 or a runtime conversion from 0005f5c0. The call's slot
    # at 0005f5ce bounds each value to a word; it does not select one path.
    rows = [row for row in census_rows("1me3b") if row["callsite"] == "0005f5cc"]
    assert rows
    assert any(not row["df_r6"] for row in rows)
    assert all(row["df_r6"] in ("", "00000000", "0000b400") for row in rows)
    assert all(not row["df_r6"] or (row["verdict"] == "selector" and row["branch"]) for row in rows)
    assert all(row["bt_r6"] == "" for row in rows)


def test_an_extension_of_a_memory_word_in_the_slot_leaves_no_value():
    # extu.w r7,r6 in the slot of the call at 00069590 extends the word that
    # mov.w at 0006958a reads from ffff31dc.
    row = census_row("7mfk", "00069590")
    assert (row["df_r6"], row["bt_r6"]) == ("", "")


def test_a_2d_implicit_entry_passes_its_base_through_the_kernel_slot():
    # 00026040 loads the shift kernel 00026ae0 from its pool and calls it once
    # for each input; its readers pass the base of the map in r4.
    rows = {row["callsite"]: row for row in census_rows("7mfk") if row["kernel"] == "00026ae0"}
    assert {site: (row["wrapper"], row["df_r4"]) for site, row in rows.items()} == {
        "0005258c": ("00026040", "0000a8ea"),
        "000526c2": ("00026040", "00009eda"),
    }


def test_a_fused_2d_implicit_entry_is_its_own_kernel():
    # 000288b4 computes both fractions and reads the cells itself; the reader
    # passes the 1ME3B copy of the 00009eda surface of 7mfk.
    rows = [row for row in census_rows("1me3b") if row["callsite"] == "0007ee7e"]
    assert [(row["kernel"], row["wrapper"], row["df_r4"]) for row in rows] == [
        ("000288b4", "000288b4", "00009ef4")
    ]


def test_a_ram_word_before_the_slot_does_not_become_a_constant():
    # The slot copies r11 into r6. r11 comes from the runtime word ffff31b6;
    # the program's memory-image value 0xffff is not a constant argument.
    rows = [row for row in census_rows("7mfk") if row["callsite"] == "0006d392"]
    assert rows
    assert [(row["kernel"], row["df_r6"]) for row in rows] == [(row["kernel"], "") for row in rows]


@pytest.mark.parametrize("layout", LAYOUTS)
def test_selector_edges_do_not_borrow_path_global_fallback_values(layout):
    stale = []
    for row in census_rows(layout):
        if row.get("verdict") != "selector" and not row.get("branch"):
            continue
        stale.extend(
            (row["kernel"], row["callsite"], row.get("branch"), register)
            for register in range(4, 8)
            if row[f"k{register}"] in ("sp", "copy") and row[f"df_r{register}"]
        )
    assert stale == [], "Regenerate the layout census with path-local selector values: " + repr(
        stale
    )


def test_the_low_range_selector_input_is_not_the_other_paths_constant():
    # 0008166c shifts a runtime word and 00081672 passes it for table 00015042.
    # The 0xc3ff from the other propagated path does not fix this argument.
    rows = [
        row
        for row in census_rows("7mfk")
        if row["callsite"] == "0008167e" and row["df_r4"] == "00015042"
    ]
    assert rows
    assert all(not row["df_r5"] for row in rows)


def test_the_high_range_selector_coordinate_is_not_one_clamp_value():
    # 00081662 extracts a runtime word. On the high branch, 0008167a subtracts
    # 0x3c00; c3ff applies only when the earlier clamp supplies ffff.
    rows = [
        row
        for row in census_rows("7mfk")
        if row["callsite"] == "0008167e" and row["df_r4"] == "00015022"
    ]
    assert rows
    assert any(not row["df_r5"] for row in rows)
    assert all(row["df_r5"] in ("", "0000c3ff") for row in rows)
    assert all(not row["df_r5"] or (row["verdict"] == "selector" and row["branch"]) for row in rows)


def test_a_missing_caller_axis_input_keeps_its_own_selector_path():
    # 000ac420 loads 16e26 only on the path selecting 16fe6. The 16fa6 path
    # follows an indirect call and has no corresponding constant r5 assignment.
    rows = [row for row in census_rows("1me3b") if row["callsite"] == "000ac426"]
    high = [row for row in rows if row["df_r4"] == "00016fe6"]
    low = [row for row in rows if row["df_r4"] == "00016fa6"]
    assert high and low
    assert all((row["df_r5"], row["k5"]) == ("00016e26", "phi") for row in high)
    assert all(not row["df_r5"] for row in low)


def test_equal_incoming_base_and_axes_survive_a_runtime_coordinate():
    # 0006a036 and 0006a03c load a10a into r4 before branching to 0006a08c and
    # 0006a09a; 0006a08a and 0006a098 load a20a. All paths load the shared axes
    # 135c8 and 135b8 before the call at 0006a0b0.
    rows = [row for row in census_rows("jk78c") if row["callsite"] == "0006a0b0"]
    assert {(row["df_r4"], row["df_r5"], row["df_r6"]) for row in rows} == {
        ("0000a10a", "000135c8", "000135b8"),
        ("0000a20a", "000135c8", "000135b8"),
    }


@pytest.mark.parametrize("layout", LAYOUTS)
def test_no_layout_emits_bt_only_rows(layout):
    # Dead incoming registers of narrower callees must not turn an agreed callsite
    # into a bt_only discrepancy.
    bt_only = [
        (row["kernel"], row["callsite"], row["bt_r4"], row["bt_r5"], row["bt_r6"])
        for row in census_rows(layout)
        if row["verdict"] == "bt_only"
    ]
    assert bt_only == []


def test_post_merge_local_literals_survive_on_selector_rows():
    # 0003c09c/0003c09e load shared axes 00011aaf/00011ab7 in the call block after
    # the table selector merge for 0003c0a2; direct pool provenance must survive
    # selector expansion without degrading to dyn or fallback.
    rows = [row for row in census_rows("7mfk") if row["callsite"] == "0003c0a2"]
    assert len(rows) == 2
    assert {(row["df_r4"], row["df_r5"], row["df_r6"]) for row in rows} == {
        ("00009e4a", "00011aaf", "00011ab7"),
        ("00009e8a", "00011aaf", "00011ab7"),
    }
    assert all((row["k5"], row["k6"]) == ("pool", "pool") for row in rows)


@pytest.mark.parametrize(
    ("layout", "callsite", "expected"),
    [
        (
            "7mfk",
            "000be39a",
            {
                ("0000a01a", "00013026", "0001304e"),
                ("0000a05a", "00013026", "0001304e"),
                ("0000a09a", "00013026", "00013046"),
                ("0000a0da", "00013026", "00013046"),
            },
        ),
        (
            "jk00c",
            "000c3f16",
            {
                ("0000a15e", "000153b7", "000153df"),
                ("0000a19e", "000153b7", "000153df"),
                ("0000a1de", "000153b7", "000153d7"),
                ("0000a21e", "000153b7", "000153d7"),
            },
        ),
        (
            "jk00d",
            "000c3f22",
            {
                ("0000a16e", "000153d7", "000153ff"),
                ("0000a1ae", "000153d7", "000153ff"),
                ("0000a1ee", "000153d7", "000153f7"),
                ("0000a22e", "000153d7", "000153f7"),
            },
        ),
        (
            "jk78c",
            "000e6e78",
            {
                ("00009cba", "00014390", "000143b0"),
                ("00009cfa", "00014390", "000143b0"),
                ("00009d3a", "00014390", "000143a8"),
                ("00009d7a", "00014390", "000143a8"),
            },
        ),
        (
            "1nd",
            "0010fbc8",
            {
                ("00009fc0", "00014826", "00014846"),
                ("0000a000", "00014826", "00014846"),
                ("0000a040", "00014826", "0001483e"),
                ("0000a080", "00014826", "0001483e"),
            },
        ),
    ],
)
def test_correlated_selector_branches_prune_infeasible_pairs(layout, callsite, expected):
    # Two branches testing the same ROM flag select the table bank and Y axis;
    # infeasible cross-branch pairs must be excluded.
    rows = [row for row in census_rows(layout) if row["callsite"] == callsite]
    assert len(rows) == 4
    assert {(row["df_r4"], row["df_r5"], row["df_r6"]) for row in rows} == expected
