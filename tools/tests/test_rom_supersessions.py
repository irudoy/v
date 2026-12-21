"""Static validation and silicon bootloader allowlist tests for ROM supersessions."""

from __future__ import annotations

from pathlib import Path
import tomllib

import pytest

from patches import rom_checksums
from tools import rom_homology
from tools import rom_supersessions


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def stock_images():
    return rom_homology.load_images()


def _valid_entry(
    source: str,
    target: str,
    *,
    mcu: str,
    flash_size: int,
    required_key32: list,
    allowed_bootloader_sha256: list[str],
    trim_scope: str = "Test vehicle trim parity",
    evidence: str = "Tracked stock pair fixture",
    tcm_pairing_note: str = "",
    **extra,
) -> dict:
    row = {
        "target": target,
        "mcu": mcu,
        "flash_size": flash_size,
        "required_key32": required_key32,
        "allowed_bootloader_sha256": allowed_bootloader_sha256,
        "trim_scope": trim_scope,
        "tcm_pairing_note": tcm_pairing_note,
        "evidence": evidence,
    }
    row.update(extra)
    return {"schema_version": 1, "supersede": {source: row}}


def test_tracked_registry_passes_cli_check(capsys):
    assert rom_supersessions.main(["--check"]) == 0
    captured = capsys.readouterr()
    assert "status=PASS" in captured.out


def test_parse_registry_accepts_int_and_hex_string_key32_and_exports_json(stock_images):
    target_data = stock_images["1PN5B"].data
    k32 = rom_supersessions.key32_5fe0(target_data)
    bl = rom_supersessions.bootloader_sha256(target_data)
    doc = _valid_entry(
        "EY00C",
        "1PN5B",
        mcu="SH7059",
        flash_size=0x180000,
        required_key32=[f"0x{k32:08X}"],
        allowed_bootloader_sha256=[bl],
        tcm_pairing_note="Verify TCM calibration",
    )
    entries = rom_supersessions.parse_registry(doc)
    assert list(entries) == ["EY00C"]
    entry = entries["EY00C"]
    assert entry.required_key32 == (k32,)
    assert entry.allowed_bootloader_sha256 == (bl,)
    assert entry.requires_full_write is True

    rom_supersessions.validate_registry(entries)

    exported = rom_supersessions.export_json(entries)
    assert exported == {
        "EY00C": {
            "source": "EY00C",
            "target": "1PN5B",
            "kind": "factory-update",
            "mcu": "SH7059",
            "flash_size": 0x180000,
            "splice_offset": rom_supersessions.LOW_ROM_END,
            "bootloader_hash_start": rom_supersessions.BOOTLOADER_HASH_START,
            "bootloader_hash_end": rom_supersessions.BOOTLOADER_HASH_END,
            "required_key32": [k32],
            "allowed_bootloader_sha256": [bl],
            "requires_full_write": True,
            "trim_scope": "Test vehicle trim parity",
            "tcm_pairing_note": "Verify TCM calibration",
            "evidence": "Tracked stock pair fixture",
        }
    }


@pytest.mark.parametrize(
    ("mutate", "pattern"),
    [
        (lambda d: d.update({"schema_version": 2}), "schema_version"),
        (lambda d: d.update({"extra": {}}), "top-level keys"),
        (lambda d: d["supersede"]["EY00C"].update({"target": "ey00e"}), "uppercase"),
        (lambda d: d["supersede"]["EY00C"].update({"target": "EY00C"}), "cannot supersede itself"),
        (lambda d: d["supersede"]["EY00C"].update({"mcu": "SH7055"}), "unsupported MCU"),
        (lambda d: d["supersede"]["EY00C"].update({"flash_size": 0x100000}), "flash_size"),
        (lambda d: d["supersede"]["EY00C"].update({"required_key32": []}), "required_key32"),
        (lambda d: d["supersede"]["EY00C"].update({"required_key32": [True]}), "required_key32"),
        (lambda d: d["supersede"]["EY00C"].update({"required_key32": ["not-hex"]}), "invalid hex"),
        (
            lambda d: d["supersede"]["EY00C"].update(
                {"required_key32": [0xF8F6B875, "0xf8f6b875"]}
            ),
            "duplicate key32",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update({"required_key32": [0x00000000]}),
            "sentinel key32",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update({"required_key32": ["0xFFFFFFFF"]}),
            "sentinel key32",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update({"allowed_bootloader_sha256": []}),
            "allowed_bootloader_sha256",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update({"allowed_bootloader_sha256": ["A" * 64]}),
            "lowercase 64-hex",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update(
                {"allowed_bootloader_sha256": ["a" * 64, "a" * 64]}
            ),
            "duplicate bootloader",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update(
                {
                    "allowed_bootloader_sha256": [
                        sorted(rom_supersessions.SENTINEL_BOOTLOADER_SHA256)[0]
                    ]
                }
            ),
            "sentinel blank/erased bootloader",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update(
                {
                    "allowed_bootloader_sha256": [
                        sorted(rom_supersessions.SENTINEL_BOOTLOADER_SHA256)[1]
                    ]
                }
            ),
            "sentinel blank/erased bootloader",
        ),
        (
            lambda d: d["supersede"]["EY00C"].update({"requires_full_write": False}),
            "requires_full_write",
        ),
        (lambda d: d["supersede"]["EY00C"].update({"trim_scope": "   "}), "trim_scope"),
        (lambda d: d["supersede"]["EY00C"].update({"evidence": ""}), "evidence"),
        (lambda d: d["supersede"]["EY00C"].update({"kind": "exact-code"}), "unsupported kind"),
        (lambda d: d["supersede"]["EY00C"].update({"unknown_field": 1}), "fields differ"),
    ],
)
def test_schema_validation_rejects_malformed_entries(mutate, pattern):
    doc = _valid_entry(
        "EY00C",
        "1PN5B",
        mcu="SH7059",
        flash_size=0x180000,
        required_key32=[0xF8F6B875],
        allowed_bootloader_sha256=["a" * 64],
    )
    mutate(doc)
    with pytest.raises(rom_supersessions.SupersessionError, match=pattern):
        rom_supersessions.parse_registry(doc)


def test_single_hop_and_cycle_rejection():
    bl = "a" * 64
    base = {
        "mcu": "SH7059",
        "flash_size": 0x180000,
        "required_key32": [0xF8F6B875],
        "allowed_bootloader_sha256": [bl],
        "trim_scope": "Scope",
        "evidence": "Evidence",
    }
    # Multi-hop chain: V1 -> V2 -> 1PN5B
    chain_doc = {
        "schema_version": 1,
        "supersede": {
            "V100A": {**base, "target": "V200B"},
            "V200B": {**base, "target": "1PN5B"},
        },
    }
    with pytest.raises(rom_supersessions.SupersessionError, match="multi-hop or cyclic"):
        rom_supersessions.parse_registry(chain_doc)

    # 2-cycle: A -> B -> A
    cycle_doc = {
        "schema_version": 1,
        "supersede": {
            "AAAA1": {**base, "target": "BBBB2"},
            "BBBB2": {**base, "target": "AAAA1"},
        },
    }
    with pytest.raises(rom_supersessions.SupersessionError, match="multi-hop or cyclic"):
        rom_supersessions.parse_registry(cycle_doc)


def test_disjointness_with_rom_inheritance_and_active_target_enforcement(stock_images):
    jk08a = stock_images["JK08A"].data
    jk_key = rom_supersessions.key32_5fe0(jk08a)
    jk_bl = rom_supersessions.bootloader_sha256(jk08a)

    # Source colliding with exact-code family member (JK00A) or canonical base (JK08A) must fail.
    for colliding_source, target_rom in (
        ("JK00A", "JK08A"),
        ("JK08A", "JK00D"),
        ("1PN5A", "1PN5B"),
    ):
        collide = rom_supersessions.parse_registry(
            _valid_entry(
                colliding_source,
                target_rom,
                mcu="SH7058",
                flash_size=0x100000,
                required_key32=[jk_key],
                allowed_bootloader_sha256=[jk_bl],
            )
        )
        with pytest.raises(rom_supersessions.SupersessionError, match="homology.toml"):
            rom_supersessions.validate_registry(collide)

    # Unregistered target must fail.
    missing_target = rom_supersessions.parse_registry(
        _valid_entry(
            "EY00C",
            "NOPE1",
            mcu="SH7058",
            flash_size=0x100000,
            required_key32=[jk_key],
            allowed_bootloader_sha256=[jk_bl],
        )
    )
    with pytest.raises(rom_supersessions.SupersessionError, match="not registered"):
        rom_supersessions.validate_registry(missing_target)

    # Parked target must fail.
    parked_rows = {
        "PARK1": ("parked", ROOT / "rom-images/23710-JK08A/1JK08A-20260726-stock.bin"),
    }
    parked_entry = rom_supersessions.parse_registry(
        _valid_entry(
            "EY00C",
            "PARK1",
            mcu="SH7058",
            flash_size=0x100000,
            required_key32=[jk_key],
            allowed_bootloader_sha256=[jk_bl],
        )
    )
    with pytest.raises(rom_supersessions.SupersessionError, match="stage='parked'"):
        rom_supersessions.validate_registry(parked_entry, image_rows=parked_rows)

    # Target MCU mismatch must fail.
    wrong_mcu = rom_supersessions.parse_registry(
        _valid_entry(
            "EY00C",
            "JK08A",
            mcu="SH7059",
            flash_size=0x180000,
            required_key32=[jk_key],
            allowed_bootloader_sha256=[jk_bl],
        )
    )
    with pytest.raises(rom_supersessions.SupersessionError, match="differs from target JK08A"):
        rom_supersessions.validate_registry(wrong_mcu)


@pytest.mark.parametrize(
    ("source", "target", "mcu", "flash_size"),
    [
        ("1NB0A", "1NB0B", "SH7058", 0x100000),
        ("1CJ0A", "1CJ0C", "SH7058", 0x100000),
        ("1NH0C", "1NH0D", "SH7058", 0x100000),
        ("1PN5A", "1PN5B", "SH7059", 0x180000),
        ("JK00C", "JK00D", "SH7058", 0x100000),
    ],
)
def test_tracked_compatible_stock_pairs_pass_bootloader_verification(
    stock_images, source, target, mcu, flash_size
):
    src_data = stock_images[source].data
    tgt_data = stock_images[target].data
    tgt_key = rom_supersessions.key32_5fe0(tgt_data)
    tgt_bl = rom_supersessions.bootloader_sha256(tgt_data)

    assert rom_supersessions.key32_5fe0(src_data) == tgt_key
    assert rom_supersessions.bootloader_sha256(src_data) == tgt_bl

    entries = rom_supersessions.parse_registry(
        _valid_entry(
            source,
            target,
            mcu=mcu,
            flash_size=flash_size,
            required_key32=[tgt_key],
            allowed_bootloader_sha256=[tgt_bl],
        )
    )
    rom_supersessions.validate_registry(entries, inheritance={})
    key32, bl_sha = rom_supersessions.verify_source_image(entries[source], src_data)
    assert key32 == tgt_key
    assert bl_sha == tgt_bl


def test_rejects_different_key_pair_1ww3a_to_1ww3b(stock_images):
    src_data = stock_images["1WW3A"].data
    tgt_data = stock_images["1WW3B"].data
    tgt_key = rom_supersessions.key32_5fe0(tgt_data)
    tgt_bl = rom_supersessions.bootloader_sha256(tgt_data)

    assert rom_supersessions.key32_5fe0(src_data) != tgt_key
    assert rom_supersessions.bootloader_sha256(src_data) != tgt_bl

    entries = rom_supersessions.parse_registry(
        _valid_entry(
            "1WW3A",
            "1WW3B",
            mcu="SH7059",
            flash_size=0x180000,
            required_key32=[tgt_key],
            allowed_bootloader_sha256=[tgt_bl],
        )
    )
    with pytest.raises(rom_supersessions.SupersessionError, match="key32@0x5FE0"):
        rom_supersessions.validate_registry(entries, inheritance={})
    with pytest.raises(rom_supersessions.SupersessionError, match="key32@0x5FE0"):
        rom_supersessions.verify_source_image(entries["1WW3A"], src_data)


def test_rejects_same_key_different_bootloader_pair_1mb6a_to_1nh0c(stock_images):
    src_data = stock_images["1MB6A"].data
    tgt_data = stock_images["1NH0C"].data
    tgt_key = rom_supersessions.key32_5fe0(tgt_data)
    tgt_bl = rom_supersessions.bootloader_sha256(tgt_data)

    # Silicon-verified invariant: identical key32 (0xD2D0924E), distinct [0x0000..0x6EFE)!
    assert rom_supersessions.key32_5fe0(src_data) == tgt_key == 0xD2D0924E
    assert rom_supersessions.bootloader_sha256(src_data) != tgt_bl

    entries = rom_supersessions.parse_registry(
        _valid_entry(
            "1MB6A",
            "1NH0C",
            mcu="SH7058",
            flash_size=0x100000,
            required_key32=[tgt_key],
            allowed_bootloader_sha256=[tgt_bl],
        )
    )
    with pytest.raises(rom_supersessions.SupersessionError, match="bootloader"):
        rom_supersessions.validate_registry(entries)
    with pytest.raises(rom_supersessions.SupersessionError, match="bootloader"):
        rom_supersessions.verify_source_image(entries["1MB6A"], src_data)


def test_extract_embedded_rom_id_matches_every_tracked_stock_image(stock_images):
    for rom, image in sorted(stock_images.items()):
        assert rom_supersessions.extract_embedded_rom_id(image.data) == rom
    with pytest.raises(rom_supersessions.SupersessionError, match="too short"):
        rom_supersessions.extract_embedded_rom_id(b"\x00" * 0x100)
    bad = bytearray(stock_images["JK08A"].data)
    bad[0x8204:0x820F] = b"BAD_ROM_ID!"
    bad[0x820F:0x821A] = b"BAD_ROM_ID!"
    with pytest.raises(rom_supersessions.SupersessionError, match="malformed"):
        rom_supersessions.extract_embedded_rom_id(bytes(bad))

    # Half-corrupted ROM ID (Copy 2 differs from Copy 1) fails closed.
    half_bad = bytearray(stock_images["JK08A"].data)
    half_bad[0x820F:0x821A] = b"1JK00A00000"
    with pytest.raises(rom_supersessions.SupersessionError, match="copy mismatch"):
        rom_supersessions.extract_embedded_rom_id(bytes(half_bad))


def test_blank_erased_target_or_source_bootloader_fails_closed(stock_images):
    jk08a = stock_images["JK08A"].data
    jk_key = rom_supersessions.key32_5fe0(jk08a)
    jk_bl = rom_supersessions.bootloader_sha256(jk08a)
    entries = rom_supersessions.parse_registry(
        _valid_entry(
            "EY00C",
            "JK08A",
            mcu="SH7058",
            flash_size=0x100000,
            required_key32=[jk_key],
            allowed_bootloader_sha256=[jk_bl],
        )
    )
    for fill in (0x00, 0xFF):
        blank_low = bytearray(jk08a)
        blank_low[: rom_supersessions.BOOTLOADER_HASH_END] = (
            bytes([fill]) * rom_supersessions.BOOTLOADER_HASH_END
        )
        with pytest.raises(rom_supersessions.SupersessionError, match="blank/erased low-ROM"):
            rom_supersessions.validate_registry(entries, image_bytes={"JK08A": bytes(blank_low)})
        with pytest.raises(rom_supersessions.SupersessionError, match="blank/erased low-ROM"):
            rom_supersessions.verify_source_image(entries["EY00C"], bytes(blank_low))
