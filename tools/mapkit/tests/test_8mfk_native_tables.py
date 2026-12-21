"""End-of-injection word curves of the 8MFK images in the native table registry.

JK00C and JK00D hold each end-of-injection curve as eight uint16 cells on an
explicit eight-word engine-speed axis, where JK08A holds eight uint8 cells on
an implicit axis. The relocated JK08A byte curves stay unsupported on both
targets, and the native table registry publishes the word curves.
"""

from pathlib import Path
from typing import TypedDict

import pytest

from tools.mapkit import rom as romkit
from tools.mapkit import vq37_native_tables

ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"
BASE = "injection_end_angle_base"
CONDITIONAL = "injection_end_angle_conditional"
AXIS = "injection_end_angle_axis"


class _EndOfInjectionSpec(TypedDict):
    writer: int
    curves: dict[str, tuple[int, set[int]]]


# The address of each curve and of their axis, with the literal words through
# which the end-of-injection writer loads it.
END_OF_INJECTION: dict[str, _EndOfInjectionSpec] = {
    "JK00C": {
        "writer": 0x58AE4,
        "curves": {
            BASE: (0x1715C, {0x58E94}),
            CONDITIONAL: (0x1717C, {0x58D10}),
            AXIS: (0x1716C, {0x58D14, 0x58E98}),
        },
    },
    "JK00D": {
        "writer": 0x58AE0,
        "curves": {
            BASE: (0x1717C, {0x58E90}),
            CONDITIONAL: (0x1719C, {0x58D0C}),
            AXIS: (0x1718C, {0x58D10, 0x58E94}),
        },
    },
}
ROMS = sorted(END_OF_INJECTION)
# The stock words of both images: the axis spans 0 to 7600 RPM, the base cells
# end the pulse 58 degrees before and the conditional cells 50 degrees after
# intake TDC.
AXIS_WORDS = [0, 64, 128, 192, 256, 352, 464, 608]
CELLS = {BASE: [133] * 8, CONDITIONAL: [160] * 8}
NAMES = {
    BASE: "End of Injection Angle - Base",
    CONDITIONAL: "End of Injection Angle - Conditional",
}


def _words(image, address):
    return [
        int.from_bytes(image.data[at : at + 2], "big") for at in range(address, address + 16, 2)
    ]


def _bindings(entity):
    return {(p.site, p.accessor, p.offset) for p in entity.pointer_bindings}


@pytest.mark.parametrize("rom", ROMS)
def test_registry_binds_the_word_curves_to_the_writer_literals(rom):
    expected = END_OF_INJECTION[rom]
    writer = expected["writer"]
    curves = expected["curves"]
    target = vq37_native_tables.load_registry()[rom]
    tables = {table.identifier: table for table in target.tables}
    axes = {axis.identifier: axis for axis in target.axes}

    assert set(tables) == {BASE, CONDITIONAL}
    assert set(axes) == {AXIS}
    assert target.absent == {}
    axis_address, axis_sites = curves[AXIS]
    axis = axes[AXIS]
    assert (axis.address, axis.length, axis.storagetype, axis.kind) == (
        axis_address,
        8,
        "uint16",
        "rpm",
    )
    assert (axis.scale_expr, axis.scale_conf) == ("x*12.5", "code")
    assert _bindings(axis) == {(site, writer, 0) for site in axis_sites}
    for role in (BASE, CONDITIONAL):
        address, sites = curves[role]
        table = tables[role]

        assert (table.address, table.width, table.height, table.storagetype) == (
            address,
            8,
            1,
            "uint16",
        )
        assert table.axis_x == (axis_address,)
        assert (table.units, table.scale_expr, table.scale_conf) == (
            "deg after intake TDC",
            "x*4-590",
            "code",
        )
        assert table.name == NAMES[role]
        assert _bindings(table) == {(site, writer, 0) for site in sites}


@pytest.mark.parametrize("rom", ROMS)
def test_apply_target_publishes_the_stock_word_curves(rom):
    expected = END_OF_INJECTION[rom]
    curves = expected["curves"]
    image = romkit.load(rom)
    maps, axes, overrides = vq37_native_tables.apply_target(rom, {}, {}, {"table": {}}, image)
    axis_key = f"{curves[AXIS][0]:08x}"

    assert axes[axis_key]["values"] == AXIS_WORDS
    assert _words(image, curves[AXIS][0]) == AXIS_WORDS
    for role in (BASE, CONDITIONAL):
        address = curves[role][0]
        key = f"{address:08x}"
        model = maps[key]

        assert (model["storagetype"], model["width"], model["dims"]) == ("uint16", 8, 1)
        assert model["axis_x"] == [axis_key]
        assert model["accessors"] == [f"{expected['writer']:08x}"]
        assert overrides["table"][key]["name"] == NAMES[role]
        assert _words(image, address) == CELLS[role]


@pytest.mark.parametrize("rom", ROMS)
def test_registry_refuses_a_byte_reading_of_a_word_curve(rom):
    # The relocated JK08A model reads eight uint8 cells, which cover half of
    # the word curve and miss its reviewed digest.
    table = next(
        table
        for table in vq37_native_tables.load_registry()[rom].tables
        if table.identifier == BASE
    )

    with pytest.raises(vq37_native_tables.NativeTableError, match="values differ"):
        vq37_native_tables._verify_block(
            rom,
            romkit.load(rom),
            vq37_native_tables.BlockSpec(
                table.address,
                table.width,
                "uint8",
                table.values_sha256,
            ),
        )


@pytest.mark.parametrize("rom", ROMS)
def test_definitions_publish_the_word_curves_on_the_explicit_axis(rom):
    curves = END_OF_INJECTION[rom]["curves"]
    axis_address = curves[AXIS][0]
    from tools.mapkit import rom_defs_pack

    roms_by_id = rom_defs_pack.load_resolved_pack(DEFS / "rom-defs")
    json_tables = {table["name"]: table for table in roms_by_id[rom]["tables"]}

    for role in (BASE, CONDITIONAL):
        address = curves[role][0]
        jt = json_tables[NAMES[role]]
        assert (jt["type"], jt["storage_type"], jt["address"], jt["size_x"]) == (
            "2D",
            "uint16",
            address,
            8,
        )
        assert jt["scaling"]["expression"] == "x*4-590"
        jx = jt["x_axis"]
        assert (jx["kind"], jx["storage_type"], jx["address"], jx["length"]) == (
            "rom",
            "uint16",
            axis_address,
            8,
        )
        assert jx["scaling"]["expression"] == "x*12.5"


def test_jk08a_keeps_the_byte_curves_on_the_implicit_axis():
    from tools.mapkit import rom_defs_pack

    roms_by_id = rom_defs_pack.load_resolved_pack(DEFS / "rom-defs")
    tables = {table["name"]: table for table in roms_by_id["JK08A"]["tables"]}

    for role, address in ((BASE, 0x12302), (CONDITIONAL, 0x1230A)):
        table = tables[NAMES[role]]

        assert (table["storage_type"], table["address"], table["size_x"]) == ("uint8", address, 8)
        assert table["x_axis"]["kind"] == "static"


def test_native_adapter_families_match_vq37_native_tables():
    from kb.adapters import native

    assert native.TABLE_TARGET_FAMILIES == vq37_native_tables.TARGET_FAMILIES
    assert set(native.TARGETS) == vq37_native_tables.SUPPORTED_TARGETS


def test_extended_sh7058_eoi_targets_publish_word_curves_on_explicit_axis():
    expected_eoi = {
        "1BA0A": (0x176C4, 0x176D4, 0x176E4),
        "1BF0A": (0x17740, 0x17750, 0x17760),
        "1BF2A": (0x17740, 0x17750, 0x17760),
        "1CA4A": (0x17BF6, 0x17C06, 0x17C16),
        "1CA5A": (0x17BF6, 0x17C06, 0x17C16),
        "1CJ0A": (0x17BF6, 0x17C06, 0x17C16),
        "1CJ1A": (0x17BF6, 0x17C06, 0x17C16),
        "1CL0A": (0x17BF6, 0x17C06, 0x17C16),
        "1CJ0C": (0x17C0A, 0x17C1A, 0x17C2A),
        "1CJ1B": (0x17C0A, 0x17C1A, 0x17C2A),
        "1NB0A": (0x17128, 0x17138, 0x17148),
        "1NB0B": (0x17128, 0x17138, 0x17148),
        "1NH0C": (0x0FF5A, 0x0FF6A, 0x0FF7A),
        "1NH1C": (0x0FF5A, 0x0FF6A, 0x0FF7A),
        "1UV1B": (0x0FF5A, 0x0FF6A, 0x0FF7A),
        "1MB6A": (0x0FF5A, 0x0FF6A, 0x0FF7A),
        "1NF2D": (0x1055E, 0x1056E, 0x1057E),
        "1NH0D": (0x1055E, 0x1056E, 0x1057E),
    }
    sh705828n_cvtc = {
        "1NH0C": (0x0C618, 0x0C898, 0x0B698, 0x0B898, 0x109CC, 0x109EC),
        "1NH1C": (0x0C618, 0x0C898, 0x0B698, 0x0B898, 0x109CC, 0x109EC),
        "1UV1B": (0x0C618, 0x0C898, 0x0B698, 0x0B898, 0x109CC, 0x109EC),
        "1MB6A": (0x0C618, 0x0C898, 0x0B698, 0x0B898, 0x109CC, 0x109EC),
        "1NF2D": (0x0CC1C, 0x0CE9C, 0x0B89C, 0x0BC9C, 0x10FD0, 0x10FF0),
        "1NH0D": (0x0CC1C, 0x0CE9C, 0x0B89C, 0x0BC9C, 0x10FD0, 0x10FF0),
    }
    cvtc_roles = (
        ("intake_cvtc_target_main_word", "Intake CVTC Target - Main"),
        ("intake_cvtc_target_cold_word", "Intake CVTC Target - Cold"),
        ("intake_cvtc_target_high_detonation_word", "Intake CVTC Target - Main (High-Detonation)"),
        (
            "intake_cvtc_target_cold_high_detonation_word",
            "Intake CVTC Target - Cold (High-Detonation)",
        ),
    )
    cvtc_axes = ("intake_cvtc_target_word_bfs_axis", "intake_cvtc_target_word_rpm_axis")
    registry = vq37_native_tables.load_registry()
    from tools.mapkit import rom_defs_pack

    roms_by_id = rom_defs_pack.load_resolved_pack(DEFS / "rom-defs")

    for rom, (base_addr, axis_addr, cond_addr) in expected_eoi.items():
        target = registry[rom]
        reg_tables = {table.identifier: table for table in target.tables}
        reg_axes = {axis.identifier: axis for axis in target.axes}
        if rom in sh705828n_cvtc:
            assert set(reg_tables) == {BASE, CONDITIONAL, *(role for role, _ in cvtc_roles)}
            assert set(reg_axes) == {AXIS, *cvtc_axes}
        else:
            assert set(reg_tables) == {BASE, CONDITIONAL}
            assert set(reg_axes) == {AXIS}
        assert target.absent == {}
        assert reg_axes[AXIS].address == axis_addr
        assert reg_tables[BASE].address == base_addr
        assert reg_tables[CONDITIONAL].address == cond_addr
        assert reg_axes[AXIS].pointer_bindings
        assert reg_tables[BASE].pointer_bindings
        assert reg_tables[CONDITIONAL].pointer_bindings
        image = romkit.load(rom)
        maps, axes, _overrides = vq37_native_tables.apply_target(rom, {}, {}, {"table": {}}, image)
        assert f"{axis_addr:08x}" in axes
        assert f"{base_addr:08x}" in maps
        assert f"{cond_addr:08x}" in maps

        json_tables = {table["name"]: table for table in roms_by_id[rom]["tables"]}
        if rom in sh705828n_cvtc:
            main_a, cold_a, hd_main_a, hd_cold_a, bfs_a, rpm_a = sh705828n_cvtc[rom]
            assert reg_axes[cvtc_axes[0]].address == bfs_a
            assert reg_axes[cvtc_axes[1]].address == rpm_a
            for (role, label), addr in zip(
                cvtc_roles, (main_a, cold_a, hd_main_a, hd_cold_a), strict=True
            ):
                assert reg_tables[role].address == addr
                assert reg_tables[role].pointer_bindings
                assert f"{addr:08x}" in maps
                jt = json_tables[label]
                assert (
                    jt["type"],
                    jt["storage_type"],
                    jt["address"],
                    jt["size_x"],
                    jt["size_y"],
                ) == ("3D", "uint16", addr, 16, 16)
                assert jt["scaling"]["expression"] == "(x-32768)*0.5"
                assert (jt["x_axis"]["address"], jt["x_axis"]["scaling"]["expression"]) == (
                    bfs_a,
                    "x*0.78125",
                )
                assert (jt["y_axis"]["address"], jt["y_axis"]["scaling"]["expression"]) == (
                    rpm_a,
                    "x*50",
                )
        for role, addr in ((BASE, base_addr), (CONDITIONAL, cond_addr)):
            jt = json_tables[NAMES[role]]
            assert (jt["type"], jt["storage_type"], jt["address"], jt["size_x"]) == (
                "2D",
                "uint16",
                addr,
                8,
            )
            assert jt["scaling"]["expression"] == "x*4-590"
            jx = jt["x_axis"]
            assert (jx["kind"], jx["storage_type"], jx["address"], jx["length"]) == (
                "rom",
                "uint16",
                axis_addr,
                8,
            )
            assert jx["scaling"]["expression"] == "x*12.5"
