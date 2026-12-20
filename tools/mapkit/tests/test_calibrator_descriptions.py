"""Tests for calibrator-oriented descriptions across all generated ROM definitions."""

from __future__ import annotations

import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from tools.mapkit import build_rom_defs, calibrator_descriptions, emit_def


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
    pack = json.loads((DEFS / "vq-rom-defs.json").read_text(encoding="utf-8"))
    roms = list(build_rom_defs.resolve_pack_roms(pack).values())
    assert len(roms) > 0
    for rdef in roms:
        rid = rdef["rom_id"]["xmlid"]
        for tbl in rdef.get("tables") or []:
            tname = tbl["name"]
            tdesc = tbl.get("description") or ""
            assert tdesc.strip(), f"{rid}: {tname} has empty description"
            violations = calibrator_descriptions.find_hygiene_violations(tdesc)
            assert not violations, f"{rid}: {tname}: {violations} ({tdesc!r})"
            for axis_name in ("x_axis", "y_axis"):
                ax = tbl.get(axis_name)
                if ax is None:
                    continue
                aname = ax["name"]
                adesc = ax.get("description") or ""
                assert adesc.strip(), (
                    f"{rid}: {tname} {axis_name} ({aname}) has empty description"
                )
                ax_violations = calibrator_descriptions.find_hygiene_violations(adesc)
                assert not ax_violations, (
                    f"{rid}: {tname} {axis_name} ({aname}): {ax_violations}"
                )


@pytest.mark.parametrize("rom", ("JK08A", "JK00D", "JK78C", "1ND0A", "1ME3B", "1EK7A"))
def test_compatibility_xml_descriptions_have_no_re_proof_leaks(rom):
    root = emit_def.resolve_rom_xml(rom)
    assert root is not None
    for table in root.findall("./table"):
        name = table.get("name") or ""
        desc = (table.findtext("./description") or "").strip()
        assert desc, f"{rom}.xml: {name} lacks <description>"
        violations = calibrator_descriptions.find_hygiene_violations(desc)
        assert not violations, f"{rom}.xml: {name}: {violations} ({desc!r})"
