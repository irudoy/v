"""The DTC registry projection must be reproducible from the exact images."""

import io
from itertools import permutations
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest

from tools.mapkit import dtc_projection
from tools.mapkit import definition_model
from tools.mapkit import rom as romkit


DEFS = Path(dtc_projection.DEFS)
EXPECTED_CODE_COUNT = {
    "JK00C": 48,
    "JK00D": 48,
    "JK78C": 39,
    "1ND0A": 39,
    "1ND3B": 39,
    "JU66B": 39,
    "1ME3B": 39,
    "1EK7A": 39,
    "1PN5A": 39,
    "1PN5B": 39,
    "1PP9A": 39,
}
EXHAUST_VTC_CODES = ["P0014", "P0024", "P0078", "P0084", "P1078", "P1078", "P1084", "P1084"]
EXPECTED_OMITTED = {
    "JK00C": [],
    "JK00D": [],
    "JK78C": EXHAUST_VTC_CODES + ["P1422"],
    "1ND0A": EXHAUST_VTC_CODES + ["P1422"],
    "1ND3B": EXHAUST_VTC_CODES + ["P1422"],
    "JU66B": EXHAUST_VTC_CODES + ["P1422"],
    "1ME3B": EXHAUST_VTC_CODES + ["P1422"],
    "1EK7A": EXHAUST_VTC_CODES + ["P1422"],
    "1PN5A": EXHAUST_VTC_CODES + ["P1422"],
    "1PN5B": EXHAUST_VTC_CODES + ["P1422"],
    "1PP9A": EXHAUST_VTC_CODES + ["P1422"],
}
EXPECTED_1EK7A_POLICY_RESTORED = {
    17: "P0420",
    18: "P0430",
    48: "P0443",
    50: "P0455",
    162: "P0139",
    163: "P0159",
    164: "P0138",
    165: "P0158",
    166: "P0137",
    167: "P0157",
    203: "P0441",
    205: "P0456",
    207: "P0442",
}
ATTRIBUTE_ALPHABET = {"00a0", "0030", "00b0", "0020", "02a0", "0000"}


@pytest.fixture(scope="module")
def source():
    return dtc_projection.read_registry(dtc_projection.SOURCE_ROM), \
        romkit.load(dtc_projection.SOURCE_ROM).data


def test_projected_roms_derives_active_non_inherited_targets_deterministically(tmp_path):
    registry = tmp_path / "roms.csv"
    sha = "0" * 64
    registry.write_text(
        "path,rom,stage,sha256,note\n"
        f"23710-JK08A/1JK08A-stock.bin,JK08A,active,{sha},source\n"
        f"23710-JK00A/1JK00A-stock.bin,JK00A,active,{sha},inherited\n"
        f"23710-JK03A/ST95320.bin,,,{sha},eeprom\n"
        f"23710-PK01A/1PK01A-stock.bin,PK01A,parked,{sha},parked\n"
        f"23710-ZZ99A/1ZZ99A-stock.bin,ZZ99A,active,{sha},target z\n"
        f"23710-1AA0A/11AA0A-stock.bin,1AA0A,active,{sha},target a\n",
        encoding="utf-8",
    )
    assert dtc_projection.projected_roms(registry) == ("1AA0A", "ZZ99A")
    assert dtc_projection.SOURCE_ROM not in dtc_projection.PROJECTED_ROMS
    assert set(dtc_projection.INHERITED_ROMS).isdisjoint(dtc_projection.PROJECTED_ROMS)
    assert dtc_projection.PROJECTED_ROMS == tuple(sorted(dtc_projection.PROJECTED_ROMS))


def test_evidence_header_is_only_accepted_for_the_canonical_registry(monkeypatch):
    header = ",".join(dtc_projection.SOURCE_FIELDS) + "\n"
    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: io.StringIO(header))
    assert dtc_projection.read_registry(dtc_projection.SOURCE_ROM) == []
    for rom in dtc_projection.PROJECTED_ROMS:
        with pytest.raises(dtc_projection.DtcProjectionError, match="unexpected header"):
            dtc_projection.read_registry(rom)


def test_projected_writer_keeps_the_nine_column_header(source):
    rows, data = source
    projected, _ = dtc_projection.project("JK00D", source_rows=rows, source=data)
    assert all(tuple(row) == dtc_projection.FIELDS for row in projected)
    handle = mock_open()
    with patch.object(Path, "open", handle):
        dtc_projection.write_registry("JK00D", projected)
    rendered = "".join(call.args[0] for call in handle().write.call_args_list)
    assert rendered.splitlines()[0] == ",".join(dtc_projection.FIELDS)
    assert "evidence" not in rendered
    assert "rom_const:" not in rendered


@pytest.mark.parametrize("part,offset", [(0, 8), (1, 3), (2, 1)])
def test_a_changed_source_span_is_rejected_not_projected(part, offset, source):
    rows, data = source
    row = next(row for row in rows if row["index"] == "17")
    spans = dtc_projection.canonical_evidence(row, dtc_projection.canonical_tables(), len(data))
    address = spans[part][0]
    changed = bytearray(data)
    changed[address + offset] ^= 1
    with pytest.raises(dtc_projection.DtcProjectionError, match=f"at {address:08x} differ"):
        dtc_projection.project("JK00D", source_rows=[row], source=changed, target=data)


def test_canonical_evidence_accepts_0x_without_losing_leading_zeroes(source):
    rows, data = source
    row = next(row for row in rows if row["index"] == "17")
    prefixed = ";".join(token.replace("=", "=0x", 1) for token in row["evidence"].split(";"))
    tables = dtc_projection.canonical_tables()
    spans = dtc_projection.canonical_evidence(row, tables, len(data))
    assert dtc_projection.canonical_evidence({**row, "evidence": prefixed}, tables, len(data)) == spans
    assert [len(raw) for _, raw in spans] == [12, 4, 2]


def test_canonical_evidence_binds_spans_by_address_in_every_token_order(source):
    rows, data = source
    row = next(row for row in rows if row["index"] == "17")
    tables = dtc_projection.canonical_tables()
    expected = dtc_projection.canonical_evidence(row, tables, len(data))
    for parts in permutations(row["evidence"].split(";")):
        assert dtc_projection.canonical_evidence(
            {**row, "evidence": ";".join(parts)}, tables, len(data)) == expected
    parts = row["evidence"].split(";")
    with pytest.raises(dtc_projection.DtcProjectionError, match="complete"):
        dtc_projection.canonical_evidence(
            {**row, "evidence": ";".join([parts[0], parts[0], parts[2]])},
            tables, len(data))


@pytest.mark.parametrize("part", range(3))
@pytest.mark.parametrize("mutation", ("short", "address", "missing"))
def test_canonical_evidence_requires_every_complete_expected_span(part, mutation, source):
    rows, data = source
    row = dict(next(row for row in rows if row["index"] == "17"))
    parts = row["evidence"].split(";")
    address, value = parts[part].strip().removeprefix("rom_const:").split("=")
    if mutation == "short":
        parts[part] = f"rom_const:{address}={value[:-2]}"
    elif mutation == "address":
        parts[part] = f"rom_const:{int(address, 16) + 4:08x}={value}"
    else:
        parts.pop(part)
    row["evidence"] = ";".join(parts)
    with pytest.raises(dtc_projection.DtcProjectionError):
        dtc_projection.canonical_evidence(row, dtc_projection.canonical_tables(), len(data))


@pytest.mark.parametrize("changes", [
    {"index": "-1"}, {"index": "297"}, {"index": "18"},
    {"dtc": "P0430"}, {"dtc": "C0420"}, {"record_addr": "00019438"},
    {"attribute_addr": "0001603c"}, {"stock_attribute": "00b0"},
    {"stock_attribute": "a0"}, {"evidence": ""},
])
def test_inconsistent_canonical_rows_are_rejected(changes, source):
    rows, data = source
    row = next(row for row in rows if row["index"] == "17")
    with pytest.raises(dtc_projection.DtcProjectionError):
        dtc_projection.project("JK00D", source_rows=[{**row, **changes}], source=data, target=data)


def test_duplicate_canonical_indices_are_rejected(source):
    rows, data = source
    with pytest.raises(dtc_projection.DtcProjectionError, match="duplicate index"):
        dtc_projection.project("JK00D", source_rows=[rows[0], rows[0]], source=data, target=data)


@pytest.mark.parametrize("prefix", "PCBU")
def test_canonical_evidence_decodes_the_full_packed_code(prefix, source):
    rows, data = source
    row = dict(next(row for row in rows if row["index"] == "17"))
    parts = row["evidence"].split(";")
    record_part = next(index for index, part in enumerate(parts)
                       if part.strip().startswith(f"rom_const:{row['record_addr']}="))
    record = bytearray.fromhex(parts[record_part].split("=")[1])
    record[6] = ("PCBU".index(prefix) << 6) | 0x04
    parts[record_part] = f"rom_const:{row['record_addr']}={record.hex()}"
    row.update(dtc=f"{prefix}0420", evidence=";".join(parts))
    tables = dtc_projection.canonical_tables()
    assert dtc_projection.canonical_evidence(row, tables, len(data))[0][1] == record
    with pytest.raises(dtc_projection.DtcProjectionError, match="differs from descriptor"):
        dtc_projection.canonical_evidence({**row, "dtc": f"{prefix}0430"}, tables, len(data))


def test_canonical_attributes_come_from_the_pointer_table(source):
    """Every canonical attribute address is the image's own stored pointer."""
    rows, data = source
    tables = dtc_projection.locate_tables(data)
    for row in rows:
        index = int(row["index"], 10)
        assert tables.record_address(index) == int(row["record_addr"], 16)
        assert tables.attribute_address(data, index) == int(
            row["attribute_addr"], 16
        )


@pytest.mark.parametrize("rom", sorted(EXPECTED_CODE_COUNT))
def test_tracked_registry_matches_projection(rom, source):
    rows, data = source
    projected, _ = dtc_projection.project(rom, source_rows=rows, source=data)
    assert dtc_projection.read_registry(rom) == projected
    assert len(projected) == EXPECTED_CODE_COUNT[rom]


@pytest.mark.parametrize("rom", sorted(EXPECTED_CODE_COUNT))
def test_projected_records_hold_their_code_and_attribute(rom):
    data = romkit.load(rom).data
    attributes = (
        {"0000", "00a0", "00a8", "00b8"}
        if rom in {"1EK7A", "1PN5A", "1PN5B", "1PP9A"}
        else ATTRIBUTE_ALPHABET
    )
    for row in dtc_projection.read_registry(rom):
        record_addr = int(row["record_addr"], 16)
        record = data[record_addr:record_addr + dtc_projection.RECORD_SIZE]
        assert dtc_projection.dtc_code(record) == row["dtc"]
        attribute = int(row["attribute_addr"], 16)
        assert data[attribute:attribute + 2].hex() == row["stock_attribute"]
        assert row["stock_attribute"] in attributes


@pytest.mark.parametrize("rom", sorted(dtc_projection.INHERITED_ROMS))
def test_exact_code_members_reproduce_the_canonical_registry(rom, source):
    """Same-address family members share one registry instead of tracking a copy."""
    rows, data = source
    projected, dropped = dtc_projection.project(rom, source_rows=rows, source=data)
    assert dropped == []
    assert projected == [
        {field: row[field] for field in dtc_projection.FIELDS} for row in rows
    ]
    assert not (DEFS / f"{rom}.dtc.csv").exists()


@pytest.mark.parametrize("rom", sorted(EXPECTED_OMITTED))
def test_editor_requires_exactly_one_matching_target_record(rom, source):
    rows, data = source
    _, dropped = dtc_projection.project(rom, source_rows=rows, source=data)
    assert sorted(record.code for record in dropped) == EXPECTED_OMITTED[rom]


def test_1ek7a_restores_byte8_policy_variants_without_secondary_collisions(source):
    rows, data = source
    projected, dropped = dtc_projection.project("1EK7A", source_rows=rows, source=data)
    absent = sorted(record.code for record in dropped if not record.target_indices)
    assert absent == EXHAUST_VTC_CODES + ["P1422"]
    unresolved = [record for record in dropped if record.target_indices]
    assert unresolved == []

    by_index = {int(row["index"], 10): row for row in projected}
    assert len(by_index) == len(projected)
    for index, code in EXPECTED_1EK7A_POLICY_RESTORED.items():
        assert index in by_index
        assert by_index[index]["dtc"] == code
        assert by_index[index]["stock_attribute"] == "00a0"

    assert {24, 218, 319, 320}.isdisjoint(by_index)
    assert by_index[168]["dtc"] == "P0138"
    assert by_index[164]["note"] != by_index[168]["note"]
    assert by_index[169]["dtc"] == "P0158"
    assert by_index[165]["note"] != by_index[169]["note"]


@pytest.mark.parametrize("mask", (0x04, 0x10, 0x14))
def test_byte8_policy_bits_match_across_calibrations(mask, source):
    rows, data = source
    row = next(row for row in rows if row["index"] == "17")
    record_addr = int(row["record_addr"], 16)
    target = bytearray(data)
    target[record_addr + 8] ^= mask
    projected, dropped = dtc_projection.project(
        "JK00D", source_rows=[row], source=data, target=target
    )
    assert dropped == []
    assert len(projected) == 1
    assert projected[0]["index"] == row["index"]
    assert projected[0]["dtc"] == row["dtc"]


@pytest.mark.parametrize("bit", (0x01, 0x02, 0x08, 0x20, 0x40, 0x80))
def test_byte8_non_policy_bits_still_prevent_matching(bit, source):
    rows, data = source
    row = next(row for row in rows if row["index"] == "17")
    record_addr = int(row["record_addr"], 16)
    target = bytearray(data)
    target[record_addr + 8] ^= bit
    projected, dropped = dtc_projection.project(
        "JK00D", source_rows=[row], source=data, target=target
    )
    assert projected == []
    assert len(dropped) == 1
    assert dropped[0].code == row["dtc"]
    assert dropped[0].exact_matches == 0
    assert int(row["index"], 10) in dropped[0].target_indices


def test_ambiguous_masked_collision_omits_record(source):
    rows, data = source
    row = next(row for row in rows if row["index"] == "17")
    tables = dtc_projection.canonical_tables()
    target = bytearray(data)
    source_record = bytearray(tables.record(data, 17))
    source_record[8] ^= 0x04
    collision_addr = tables.record_address(18)
    target[collision_addr:collision_addr + dtc_projection.RECORD_SIZE] = source_record
    projected, dropped = dtc_projection.project(
        "JK00D", source_rows=[row], source=data, target=target
    )
    assert projected == []
    assert len(dropped) == 1
    assert dropped[0].code == row["dtc"]
    assert dropped[0].exact_matches == 2
    assert dropped[0].target_indices == (17, 18)


def test_match_key_rejects_wrong_record_length():
    for bad in (b"", b"\x00" * 11, b"\x00" * 13):
        with pytest.raises(ValueError, match="expected 12-byte"):
            dtc_projection._match_key(bad)


def test_duplicate_source_match_keys_raise_value_error(source):
    rows, data = source
    row_a = next(row for row in rows if row["index"] == "17")
    row_b = dict(next(row for row in rows if row["index"] == "18"))
    tables = dtc_projection.canonical_tables()
    colliding = bytearray(tables.record(data, 17))
    colliding[8] ^= 0x04
    mutated = bytearray(data)
    addr_b = tables.record_address(18)
    mutated[addr_b:addr_b + dtc_projection.RECORD_SIZE] = colliding
    parts = row_b["evidence"].split(";")
    record_part = next(
        idx for idx, part in enumerate(parts)
        if part.strip().startswith(f"rom_const:{row_b['record_addr']}=")
    )
    parts[record_part] = f"rom_const:{row_b['record_addr']}={colliding.hex()}"
    row_b.update(dtc=row_a["dtc"], evidence=";".join(parts))
    with pytest.raises(ValueError, match="collapse to the same match key"):
        dtc_projection.project(
            "JK00D", source_rows=[row_a, row_b], source=mutated, target=data
        )


def test_definition_model_preserves_target_byte8_stock_bytes_on_1ek7a():
    image = romkit.load("1EK7A")
    switches = {entry["name"]: entry for entry in definition_model.dtc_switches("1EK7A", image=image)}
    expected_byte8 = {
        ("P0420", 17): 0x14,
        ("P0443", 48): 0x10,
        ("P0441", 203): 0x04,
    }
    for (dtc, index), byte8 in expected_byte8.items():
        entry = switches[f"DTC {dtc} [index {index}] - 1/2 Descriptor"]
        enabled = next(s for s in entry["state"] if s["name"] == "Enabled (Stock)")
        stock_bytes = bytes.fromhex(enabled["data"])
        addr = int(entry["storageaddress"], 16)
        assert stock_bytes == image.data[addr:addr + dtc_projection.RECORD_SIZE]
        assert stock_bytes[8] == byte8


SH705828N_PARKED = (
    ("1NH0C", "23710-1NH0C/11NH0C-20261129-stock.bin", 0x1227C, 294, 0x13044),
    ("1NH1C", "23710-1NH1C/11NH1C-20261129-stock.bin", 0x1227C, 294, 0x13044),
    ("1UV1B", "23710-1UV1B/11UV1B-20261129-stock.bin", 0x1227C, 294, 0x13044),
    ("1MB6A", "23710-1MB6A/11MB6A-20261129-stock.bin", 0x1227C, 294, 0x13044),
    ("1NH0D", "23710-1NH0D/11NH0D-20261129-stock.bin", 0x12880, 294, 0x13648),
    ("1NF2D", "23710-1NF2D/11NF2D-20261129-stock.bin", 0x12880, 294, 0x13648),
)


@pytest.mark.parametrize("rom,relpath,start,count,pointer_base", SH705828N_PARKED)
def test_sh705828n_lower_calibration_dtc_tables_locate_and_project(
    rom, relpath, start, count, pointer_base, source
):
    rows, data = source
    target_data = (dtc_projection.ROOT / "rom-images" / relpath).read_bytes()
    tables = dtc_projection.locate_tables(target_data)
    assert (tables.start, tables.count, tables.pointer_base) == (start, count, pointer_base)
    assert dtc_projection.dtc_code(tables.record(target_data, 0)) == "P0500"
    assert dtc_projection.dtc_code(tables.record(target_data, count - 1)) == "P0116"

    projected, dropped = dtc_projection.project(
        rom, source_rows=rows, source=data, target=target_data
    )
    assert len(projected) == 47
    assert sorted(record.code for record in dropped) == ["P1422"]
    sh705828n_attributes = ATTRIBUTE_ALPHABET | {"04a0", "06a0"}
    for row in projected:
        attr = int(row["attribute_addr"], 16)
        assert target_data[attr : attr + 2].hex() == row["stock_attribute"]
        assert row["stock_attribute"] in sh705828n_attributes
