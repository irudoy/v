from pathlib import Path

from romcore import rom as romkit

ROOT = Path(__file__).resolve().parents[3]
DEFS = ROOT / "defs"
ROMS = ("JK00A", "JK03A", "JK03B", "JK08A")


def _rom_defs_pack():
    from romcore import rom_defs_pack

    return {"roms": rom_defs_pack.load_resolved_pack(DEFS / "rom-defs")}


def _json_signature(rom_entry):
    tables = rom_entry["tables"]
    return {
        "xmlid": rom_entry["rom_id"]["xmlid"],
        "internalid": rom_entry["rom_id"]["internal_id_string"],
        "cal_tables": sum(1 for t in tables if t["type"] in {"1D", "2D", "3D"}),
        "switches": sum(1 for t in tables if t["type"] == "Switch"),
        "bitwise": sum(1 for t in tables if t["type"] == "BitwiseSwitch"),
        "table_addresses": sorted(t["address"] for t in tables),
        "checksum_layout": rom_entry["checksum_layout"],
    }


def test_exact_family_editor_artifacts_share_structure_and_keep_identity():
    pack = _rom_defs_pack()
    json_sigs = {rom: _json_signature(pack["roms"][rom]) for rom in ROMS}
    canonical_json = json_sigs["JK08A"]

    for rom in ROMS:
        assert json_sigs[rom]["xmlid"] == rom
        assert json_sigs[rom]["internalid"] == rom
        assert json_sigs[rom]["cal_tables"] == canonical_json["cal_tables"]
        assert json_sigs[rom]["switches"] == canonical_json["switches"]
        assert json_sigs[rom]["bitwise"] == canonical_json["bitwise"]
        assert json_sigs[rom]["table_addresses"] == canonical_json["table_addresses"]
        assert json_sigs[rom]["checksum_layout"] == canonical_json["checksum_layout"]


def test_1ek7a_editors_publish_the_1me3b_stock_calibration_roles():
    pack = _rom_defs_pack()
    extra_banks = tuple(f"Map {bank} - " for bank in range(2, 6))
    stock_names = {}
    for rom in ("1ME3B", "1EK7A"):
        names = [
            table["name"]
            for table in pack["roms"][rom]["tables"]
            if table["type"] in {"1D", "2D", "3D"}
        ]
        stock = [
            name.removeprefix("Map 1 - ").removesuffix(" [stored count]")
            for name in names
            if not name.startswith(extra_banks)
        ]
        stock_names[rom] = set(stock)
        assert len(stock_names[rom]) == len(stock)
    assert stock_names["1ME3B"] < stock_names["1EK7A"]
    assert stock_names["1EK7A"] - stock_names["1ME3B"] == {
        "Misfire Monitor - Crank Drag Threshold Surface D",
        "Misfire Monitor - Crank Drag Threshold Surface E",
    }


def test_1ek7a_knock_threshold_uses_its_stock_engine_speed_grid():
    pack = _rom_defs_pack()
    image = romkit.load("1EK7A")
    rpm = [str(int(raw * 12.5)) for raw in image.values(0x1767E, 16, "uint16")]

    json_table = next(
        t
        for t in pack["roms"]["1EK7A"]["tables"]
        if t["name"] == "Knock Threshold by Evaluator Channel"
    )
    assert json_table["address"] == 0x12264
    assert json_table["scaling"]["units"] == "Stored count"
    assert [format(v, ".15g") for v in json_table["x_axis"]["static_values"]] == rpm
