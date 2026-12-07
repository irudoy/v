"""Tests for calibrator-oriented descriptions across all generated ROM definitions."""

from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from tools.can_dashboard.rom.defs import default_definition_pack_path, load_definition_pack
from tools.mapkit import calibrator_descriptions


ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"


def test_catalog_loads_cleanly_and_passes_hygiene():
    catalog = calibrator_descriptions.load_catalog()
    assert len(catalog.tables) > 100
    assert len(catalog.switches) >= 5
    assert len(catalog.axes) > 50


@pytest.mark.parametrize(
    ("bad_text", "expected"),
    [
        ("Writes to 0xFFFF122A every 10 ms.", "hex address"),
        ("Reads ffff2466.bit6 on entry.", "RAM address"),
        ("Looked up by FUN_0004afdc.", "function symbol"),
        ("Reads ROM8[0x8a27] directly.", "raw ROM read"),
        ("Compare uint16[ffff10be] against threshold.", "raw RAM cast"),
        ("Uses the target-local operand at 0000a2ac.", "relocation boilerplate"),
    ],
)
def test_hygiene_gate_rejects_reverse_engineering_proof_tokens(bad_text, expected):
    violations = calibrator_descriptions.find_hygiene_violations(bad_text)
    assert any(expected in item for item in violations), violations


def test_every_json_table_parameter_and_axis_has_clean_calibrator_description():
    pack = load_definition_pack(default_definition_pack_path())
    assert len(pack.roms) > 0
    for rdef in pack.roms:
        rid = rdef.rom_id.xmlid
        for tbl in rdef.tables:
            assert tbl.description.strip(), f"{rid}: {tbl.name} has empty description"
            violations = calibrator_descriptions.find_hygiene_violations(tbl.description)
            assert not violations, f"{rid}: {tbl.name}: {violations} ({tbl.description!r})"
            for axis_name, ax in (("x_axis", tbl.x_axis), ("y_axis", tbl.y_axis)):
                if ax is None:
                    continue
                assert ax.description.strip(), (
                    f"{rid}: {tbl.name} {axis_name} ({ax.name}) has empty description"
                )
                ax_violations = calibrator_descriptions.find_hygiene_violations(ax.description)
                assert not ax_violations, (
                    f"{rid}: {tbl.name} {axis_name} ({ax.name}): {ax_violations}"
                )


@pytest.mark.parametrize("rom", ("JK08A", "JK00D", "JK78C", "1ND0A", "1ME3B", "1EK7A"))
def test_compatibility_xml_descriptions_have_no_re_proof_leaks(rom):
    root = ET.parse(DEFS / f"{rom}.xml").getroot().find("./rom")
    assert root is not None
    for table in root.findall("./table"):
        name = table.get("name") or ""
        desc = (table.findtext("./description") or "").strip()
        assert desc, f"{rom}.xml: {name} lacks <description>"
        violations = calibrator_descriptions.find_hygiene_violations(desc)
        assert not violations, f"{rom}.xml: {name}: {violations} ({desc!r})"
