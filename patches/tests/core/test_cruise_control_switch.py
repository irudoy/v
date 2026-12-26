"""Static checks for the Cruise Control Switch of patches/cruise-control-switch.md.

Bind the switch tables below to the stock images, editor definitions, mailbox
tables, DTC group bytes, monitor instructions, and calibration transfer of the
ROM builder.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

import pytest
from romcore import rom as romkit
from romcore import rom_checksums

from kb import api as kb_api
from kb import match
from patches import apply_calibration, build_rom, extract_calibration
from tools.mapkit.sh2_interpreter import sext, u16

ROOT = Path(__file__).resolve().parents[3]
HOMOLOGY_PATH = ROOT / "rom-images/homology.toml"
OVERRIDES_PATH = ROOT / "defs/JK08A.overrides.toml"
NAME = "Cruise Control Switch"
NOT_INSTALLED = "Not Installed"
ICC = "ICC Switch (5 Buttons)"
# Layouts without the switch: image, configuration byte.
WITHOUT_SWITCH = {"jk78c": ("JK78C", 0x894F), "1me3b": ("1ME3B", 0x8A62)}
FIRST_LADDERS = {"JK08A": 0x24C08, "1NF2D": 0x252D8, "1EK7A": 0x26BD0}
# Mailbox table per layout and the ICC records of JK08A: identifier, type, DLC.
MAILBOXES = {
    "7mfk": (0x975A, 32),
    "jk00c": (0x9822, 32),
    "jk00d": (0x9832, 32),
    "1nf2d": (0x9624, 36),
    "1nd": (0x975C, 32),
    "1ek7a": (0x9944, 36),
}
ICC_RECORDS = {0x975A: (0x239, 3, 5), 0x975E: (0x2B0, 1, 8), 0x979A: (0x1A5, 1, 5)}
COMMON_FRAMES = {0x551, 0x580, 0x6E2}
# DTC group enable table per layout and the byte of the steering switch group.
GROUP_TABLES = {
    "7mfk": 0x186C8,
    "jk00c": 0x1B638,
    "jk00d": 0x1B658,
    "1nf2d": 0x1226C,
    "1nd": 0x1AEDC,
    "1ek7a": 0x1B9E0,
}
GROUP_BYTE = 0x28
# Monitor entry, literal load of the configuration byte, literal load of the
# group table.
MONITORS = {
    "7mfk": (0x000913D0, 0x000913DC, 0x00091410),
    "jk00c": (0x0009608C, 0x00096098, 0x000960CC),
    "jk00d": (0x00096078, 0x00096084, 0x000960B8),
    "1nf2d": (0x00099FB4, 0x00099FBC, 0x00099FE0),
    "1nd": (0x000D1CBC, 0x000D1CC4, 0x000D1CE8),
    "1ek7a": (0x000E6828, 0x000E6830, 0x000E6854),
}
# Facelift SH705828N siblings whose stock byte at 0x8A33 already sets bit 0
# and which therefore omit the Cruise Control Switch from editor definitions.
FACELIFT_STOCK_ENABLED = (
    ("1NH0C", 0x8A33),
    ("1NH1C", 0x8A33),
    ("1UV1B", 0x8A33),
    ("1MB6A", 0x8A33),
    ("1NH0D", 0x8A33),
)
BUILDS = ("JK00A", "1ND0A", "1EK7A")


# Configuration byte per switch state.
STATES = {NOT_INSTALLED: 0x00, ICC: 0x2B}
# Images with the switch: image, layout, configuration byte, stock byte, stock state.
SITES = [
    ("JK08A", "7mfk", 0x8B28, 0x2B, ICC),
    ("JK00A", "7mfk", 0x8B28, 0x00, NOT_INSTALLED),
    ("JK03A", "7mfk", 0x8B28, 0x00, NOT_INSTALLED),
    ("JK03B", "7mfk", 0x8B28, 0x00, NOT_INSTALLED),
    ("JK00C", "jk00c", 0x8B59, 0x00, NOT_INSTALLED),
    ("JK00D", "jk00d", 0x8B5A, 0x00, NOT_INSTALLED),
    ("1NF2D", "1nf2d", 0x8A33, 0x00, NOT_INSTALLED),
    ("1ND0A", "1nd", 0x8A11, 0x00, NOT_INSTALLED),
    ("1ND3B", "1nd", 0x8A11, 0x00, NOT_INSTALLED),
    ("1EK7A", "1ek7a", 0x8AD9, 0x00, NOT_INSTALLED),
]
# Window of the first ladder in A/D counts and the code of each button.
WINDOWS = [
    ("MAIN", 0, 108, 0x01),
    ("CANCEL", 224, 317, 0x02),
    ("DISTANCE", 416, 489, 0x04),
    ("SET/COAST", 578, 636, 0x08),
    ("RESUME/ACCELERATE", 720, 764, 0x10),
    ("all released", 850, 883, 0x20),
    ("open input", 940, 65535, 0x40),
]


def _layouts() -> dict[str, str]:
    families = tomllib.loads(HOMOLOGY_PATH.read_text(encoding="utf-8"))["family"]
    layouts: dict[str, str] = {}
    for family in families.values():
        layouts.update(
            {str(image): str(layout) for layout, image in family.get("layouts", {}).items()}
        )
        if family.get("same_address_inheritance"):
            (layout,) = family["layouts"]
            for member in family["members"]:
                layouts.setdefault(str(member), str(layout))
    return layouts


def _site(image: str) -> tuple[str, str, int, int, str]:
    (site,) = [site for site in SITES if site[0] == image]
    return site


def _patched(data: bytes, changes: dict[int, int]) -> bytes:
    patched = bytearray(data)
    for address, value in changes.items():
        patched[address] = value
    return bytes(patched)


def _image(image: str, state: str | None = None) -> bytes:
    data = bytes(romkit.load(image).data)
    if state is None:
        return data
    return _patched(data, {_site(image)[2]: STATES[state]})


def test_sites_hold_the_stated_stock_bytes() -> None:
    layouts = _layouts()
    assert set(STATES) == {NOT_INSTALLED, ICC}
    assert {site[4] for site in SITES} == set(STATES)
    for image, layout, byte, stock, state in SITES:
        assert layouts[image] == layout, image
        assert romkit.load(image).data[byte] == stock == STATES[state], image
    assert not set(WITHOUT_SWITCH) & {site[1] for site in SITES}
    for layout, (image, byte) in WITHOUT_SWITCH.items():
        assert layouts[image] == layout
        value = romkit.load(image).data[byte]
        assert value & 0x01, image
    for image, byte in FACELIFT_STOCK_ENABLED:
        assert romkit.load(image).data[byte] & 0x01, image


@pytest.mark.parametrize("image,site", FIRST_LADDERS.items())
def test_first_icc_ladder_is_the_jk08a_ladder(image: str, site: int) -> None:
    data = romkit.load(image).data
    ladder = [u16(data, site + 2 * index) for index in range(2 * len(WINDOWS))]
    assert ladder == [bound for _, low, high, _ in WINDOWS for bound in (low, high)]


def _records(data: bytes, base: int, count: int):
    for index in range(count):
        at = base + 4 * index
        yield at, data[at], data[at + 1], u16(data, at + 2) >> 5


def test_images_with_the_switch_configure_no_icc_mailbox() -> None:
    jk08a = {
        at: (identifier, kind, length)
        for at, kind, length, identifier in _records(romkit.load("JK08A").data, *MAILBOXES["7mfk"])
    }
    for at, record in ICC_RECORDS.items():
        assert jk08a[at] == record, hex(at)
    icc = {identifier for identifier, _, _ in ICC_RECORDS.values()}
    for image, layout, _, _, _ in SITES:
        if image == "JK08A":
            continue
        records = list(_records(romkit.load(image).data, *MAILBOXES[layout]))
        identifiers = {identifier for _, _, _, identifier in records}
        assert identifiers >= COMMON_FRAMES, image
        assert not icc & identifiers, image
        if layout == "7mfk":
            by_address = {at: (kind, identifier) for at, kind, _, identifier in records}
            assert all(by_address[at] == (5, 0) for at in ICC_RECORDS), image


def _literal(data: bytes, pc: int) -> tuple[int, int]:
    word = u16(data, pc)
    assert word >> 12 == 0xD, hex(pc)
    at = (pc & ~3) + 4 + (word & 0xFF) * 4
    return (word >> 8) & 0xF, int.from_bytes(data[at : at + 4], "big")


def _branch(pc: int, word: int) -> int:
    if word >> 12 == 0xA:
        return pc + 4 + 2 * sext(word & 0xFFF, 12)
    return pc + 4 + 2 * sext(word & 0xFF, 8)


def _shape(word: int) -> int:
    """The opcode and registers of an instruction without its displacement or immediate."""
    top, group = word >> 12, (word >> 8) & 0xF
    if top in (0xA, 0xB):
        return word & 0xF000
    if top in (0x9, 0xD, 0xE) or (top == 0x8 and group in (0x9, 0xB, 0xD, 0xF)):
        return word & 0xFF00
    return word


def _exit(data: bytes, pc: int) -> int:
    """The exit of the bit 0 test that follows the load of the configuration byte."""
    words = [u16(data, pc + 2 * index) for index in range(5)]
    if words[0] == 0xC801 and words[1] >> 8 == 0x89:
        return _branch(pc + 2, words[1])
    assert words[0] == 0xC901 and words[1] == 0x2008 and words[2] >> 8 == 0x8F, hex(pc)
    assert words[4] >> 12 == 0xA, hex(pc)
    return _branch(pc + 8, words[4])


@pytest.mark.slow
def test_dtc_group_byte_and_the_monitors_that_read_it() -> None:
    layouts = {site[1]: site for site in SITES}
    for image, layout, _, _, _ in SITES:
        value = romkit.load(image).data[GROUP_TABLES[layout] + GROUP_BYTE]
        assert value == (0x7F if image == "JK08A" else 0x00), image
    for layout, (entry, configuration, group) in MONITORS.items():
        image, _, byte, _, _ = layouts[layout]
        data = romkit.load(image).data
        owner = match.code(layout).owner
        assert owner[configuration] == owner[group] == entry, layout
        register, value = _literal(data, configuration)
        assert value == byte, layout
        assert u16(data, configuration + 2) == 0x6000 | register << 4, layout
        assert _exit(data, configuration + 4) > group + 4, layout
        register, value = _literal(data, group)
        assert value == GROUP_TABLES[layout], layout
        assert u16(data, group + 2) == 0xE000 | GROUP_BYTE, layout
        assert u16(data, group + 4) == 0x000C | register << 4, layout
    source = romkit.load("JK08A").data
    entry, _, group = MONITORS["7mfk"]
    shapes = [_shape(u16(source, pc)) for pc in range(entry, group + 6, 2)]
    for layout in ("jk00c", "jk00d"):
        image = layouts[layout][0]
        data = romkit.load(image).data
        start, _, end = MONITORS[layout]
        assert [_shape(u16(data, pc)) for pc in range(start, end + 6, 2)] == shapes, layout
    rows = [
        row for row in kb_api.diagnostic_bindings("7mfk") if row["firmware_addr"] == f"{entry:08x}"
    ]
    assert any(row["diagnostic_key"] == "P1564" for row in rows)


def _json_switches(
    pack_by_rom: Mapping[str, Mapping[Any, Any]], image: str
) -> list[dict[str, Any]]:
    return [
        table
        for table in pack_by_rom[image]["tables"]
        if table["type"] == "Switch" and table["name"] == NAME
    ]


def test_definitions_publish_canonical_four_state_cruise_switch() -> None:
    expected_states = [
        ("Not Installed", 0x00),
        ("Standard ASCD (4 Buttons)", 0x49),
        ("ICC Early (5 Buttons)", 0x2B),
        ("ICC (5 Buttons)", 0x3B),
    ]
    expected_bytes = [value for _name, value in expected_states]
    overrides = tomllib.loads(OVERRIDES_PATH.read_text(encoding="utf-8"))
    (entry,) = [switch for switch in overrides["switch"] if switch["name"] == NAME]
    assert int(entry["address"], 16) == _site("JK08A")[2]
    assert [(state["name"], int(state["data"], 16)) for state in entry["state"]] == expected_states
    from romcore import rom_defs_pack

    pack_by_rom = rom_defs_pack.load_resolved_pack(ROOT / "defs/rom-defs")
    for image, _, byte, stock, _state in SITES:
        (jtable,) = _json_switches(pack_by_rom, image)
        assert jtable["address"] == byte, image
        jstates = [(item["name"], int(item["data_hex"], 16)) for item in jtable["states"]]
        assert jstates == expected_states, image
        assert stock in expected_bytes, image
        assert "steering-wheel cruise control resistor ladder" in (
            jtable.get("description") or ""
        ), image
    for image, _ in (*WITHOUT_SWITCH.values(), *FACELIFT_STOCK_ENABLED):
        (jtable,) = _json_switches(pack_by_rom, image)
        jstates = [(item["name"], int(item["data_hex"], 16)) for item in jtable["states"]]
        assert jstates == expected_states, image
        stock_byte = romkit.load(image).data[jtable["address"]]
        assert stock_byte in expected_bytes, image


@pytest.mark.parametrize("image", BUILDS)
def test_calibration_transfer_carries_the_configuration_byte(image: str) -> None:
    byte = _site(image)[2]
    layout = rom_checksums.layout_for_rom(image, for_build=True)
    data = bytes(rom_checksums.recalculate(_image(image, ICC), layout))
    calibration = extract_calibration.extract(data, source_name=f"{image} with {ICC}").calibration
    assert [(item.address, item.data) for item in calibration.elements] == [
        (byte, bytes((STATES[ICC],)))
    ]
    build = build_rom.build_image(_image(image), source_name=f"{image} stock")
    result = apply_calibration.apply(build.data, calibration)
    assert result.rom == image
    assert result.data[byte] == STATES[ICC]
    assert rom_checksums.verify(result.data, layout).valid
