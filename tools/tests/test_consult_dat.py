"""Tests for tools.consult_dat Hitachi CAN ECM .dat parser and converter."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from patches import rom_checksums
from tools import consult_dat

REPO_ROOT = Path(__file__).resolve().parents[2]
JK08A_STOCK = REPO_ROOT / "rom-images" / "23710-JK08A" / "1JK08A-20260726-stock.bin"
EK7A_STOCK = REPO_ROOT / "rom-images" / "23710-1EK7A" / "11EK7A-20261122-stock.bin"
ME3B_STOCK = REPO_ROOT / "rom-images" / "23710-1ME3B" / "11ME3B-20260825-stock.bin"


def test_feistel_word_roundtrip_and_known_vectors() -> None:
    # Verified against 237101EK7B.dat (key 0xf8f6b875) and stock 1EK7A
    assert consult_dat.decrypt_word(0x42BD2334, 0xF8F6B875) == 0xFFFFFFFF
    assert consult_dat.decrypt_word(0x30B8DD34, 0xF8F6B875) == 0x01FFFFFF
    assert consult_dat.encrypt_word(0xFFFFFFFF, 0xF8F6B875) == 0x42BD2334
    assert consult_dat.encrypt_word(0x01FFFFFF, 0xF8F6B875) == 0x30B8DD34

    for key in (0x00000000, 0xF8F6B875, 0xCA908466, 0x04C9BD9F, 0xFFFFFFFF):
        for word in (0x00000000, 0xFFFFFFFF, 0x12345678, 0x3131454B, 0x99C0FFFF):
            enc = consult_dat.encrypt_word(word, key)
            assert consult_dat.decrypt_word(enc, key) == word


def test_find_candidate_keys_contains_true_key() -> None:
    enc_ffff = consult_dat.encrypt_word(0xFFFFFFFF, 0xCA908466)
    cands = consult_dat.find_candidate_keys_for_erased_word(enc_ffff)
    assert 0xCA908466 in cands
    assert 1 <= len(cands) <= 128


@pytest.mark.parametrize(
    ("stock_path", "rom_key", "sw_id", "pn", "key"),
    [
        (JK08A_STOCK, "JK08A", "7MFKAVN86", "1JK08A00000", 0xCA908466),
        (ME3B_STOCK, "1ME3B", "9FZ3V5DD1", "11ME3B00000", 0x04C9BD9F),
        (EK7A_STOCK, "1EK7A", "3VQVE1N5", "11EK7A00000", 0xF8F6B875),
    ],
)
def test_roundtrip_real_stock_rom_through_dat(
    tmp_path: Path,
    stock_path: Path,
    rom_key: str,
    sw_id: str,
    pn: str,
    key: int,
) -> None:
    stock = stock_path.read_bytes()
    dat_bytes = consult_dat.build_dat(
        stock,
        key=key,
        software_id=sw_id,
        part_numbers=(pn, "11UX0A00000"),
        start_address=0x8200,
    )
    dat_file = tmp_path / f"{rom_key}.dat"
    dat_file.write_bytes(dat_bytes)

    container, dec = consult_dat.convert_dat_file(
        dat_file,
        bootloader_path=stock_path,
        rom=rom_key,
    )
    assert container.software_id == sw_id
    assert container.part_numbers == (pn, "11UX0A00000")
    assert dec.key == key
    assert dec.image == stock
    assert dec.checksum_report.valid
    assert dec.checksum_report.registered_rom == rom_key

    # Double-check directly with patches.rom_checksums
    layout = rom_checksums.layout_for_rom(rom_key, for_build=True)
    assert rom_checksums.verify(dec.image, layout).valid


def test_no_bootloader_analysis_mode_passes_application_checksums(tmp_path: Path) -> None:
    stock = ME3B_STOCK.read_bytes()
    dat_bytes = consult_dat.build_dat(
        stock,
        key=0x04C9BD9F,
        software_id="9FZ3V5DD1",
        part_numbers=("11ME3B00000",),
        start_address=0x8200,
    )
    dat_file = tmp_path / "1ME3B.dat"
    dat_file.write_bytes(dat_bytes)

    _container, dec = consult_dat.convert_dat_file(dat_file)
    assert not dec.has_bootloader
    assert dec.image[:0x8200] == b"\xff" * 0x8200
    assert dec.image[0x8200:] == stock[0x8200:]
    assert dec.checksum_report.valid
    assert "boot_sum16" in dec.checksum_report.skipped


def test_corrupted_integrity_layers_rejected() -> None:
    # Small synthetic valid .dat
    img = bytearray(b"\xff" * 0x8400)
    img[0x8200:0x821A] = b"\x12\x34\xff\xff1TEST1000001TEST100000"
    dat = bytearray(
        consult_dat.build_dat(
            bytes(img),
            key=0xF8F6B875,
            software_id="3VQVE1N5",
            part_numbers=("1TEST100000",),
            start_address=0x8200,
        )
    )
    # Valid baseline
    parsed = consult_dat.parse_dat(bytes(dat))
    assert len(parsed.frames) == 4

    # 1. Corrupt file trailer CRC-16/XMODEM
    bad_tail = bytearray(dat)
    bad_tail[-1] ^= 0x01
    with pytest.raises(consult_dat.ConsultDatError, match="trailer CRC-16/XMODEM"):
        consult_dat.parse_dat(bytes(bad_tail))

    # 2. Corrupt a frame payload byte and update trailer so frame CRC-16/X.25 catches it
    bad_frame = bytearray(dat)
    bad_frame[37 + 15 + 12] ^= 0x80
    bad_frame[-2:] = struct.pack(">H", consult_dat.crc16_xmodem(bytes(bad_frame[:-2])))
    with pytest.raises(consult_dat.ConsultDatError, match="CRC-16/X.25"):
        consult_dat.parse_dat(bytes(bad_frame))

    # 3. Corrupt 0xA1 header byte and update trailer so header sum8 catches it
    bad_hdr = bytearray(dat)
    bad_hdr[12] ^= 0x01
    bad_hdr[-2:] = struct.pack(">H", consult_dat.crc16_xmodem(bytes(bad_hdr[:-2])))
    with pytest.raises(consult_dat.ConsultDatError, match="0xA1 header sum8"):
        consult_dat.parse_dat(bytes(bad_hdr))


def test_cli_inspect_and_convert(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stock = JK08A_STOCK.read_bytes()
    dat_file = tmp_path / "jk08a.dat"
    out_bin = tmp_path / "jk08a_out.bin"
    dat_file.write_bytes(
        consult_dat.build_dat(
            stock,
            key=0xCA908466,
            software_id="7MFKAVN86",
            part_numbers=("1JK08A00000",),
            start_address=0x8200,
        )
    )

    rc = consult_dat.main(["inspect", str(dat_file), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["key"] == "0xca908466"
    assert payload["rom_checksums"]["valid"] is True

    rc2 = consult_dat.main(
        ["convert", str(dat_file), "-o", str(out_bin), "--bootloader", str(JK08A_STOCK), "--json"]
    )
    assert rc2 == 0
    assert out_bin.read_bytes() == stock


def _make_ik2_header(payload6: bytes) -> bytes:
    rec = bytearray(b"\x86\x18\x00" + payload6.ljust(6, b"\x00")[:6])
    rec.append(sum(rec) & 0xFF)
    return bytes(rec)


def _make_ik2_frame(bank: int, addr: int, payload: bytes, *, meta0: bool = False) -> bytes:
    assert len(payload) == 0x20
    rec = bytearray(
        bytes([0x28, 0x34, bank, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF, 0x20])
        + payload
    )
    crc = 0xAA1E if meta0 else consult_dat.crc16_xmodem(memoryview(rec)[3:])
    rec.extend(struct.pack(">H", crc))
    rec.append(sum(rec) & 0xFF)
    return bytes(rec)


def test_tcm_ik2_mpc555_plaintext_and_sum16(tmp_path: Path) -> None:
    app = bytearray(b"\xff" * 0x100)
    app[0:8] = b"CBBB0202"
    app[0x80:0x88] = b"DAC14933"
    sum16 = sum(app) & 0xFFFF
    meta_pl = struct.pack(">H", sum16) + b"\x00" * 30

    dat = bytearray()
    dat.extend(_make_ik2_header(b"\xff" * 6))
    dat.extend(_make_ik2_header(b" 74398"))
    dat.extend(_make_ik2_header(b"\x00" * 6))
    dat.extend(_make_ik2_frame(0x80, 0x000000, meta_pl, meta0=True))
    for off in range(0, len(app), 0x20):
        dat.extend(_make_ik2_frame(0x82, 0x010000 + off, bytes(app[off : off + 0x20])))

    p = tmp_path / "mpc555.dat"
    p.write_bytes(bytes(dat))
    container, dec = consult_dat.convert_dat_file(p)
    assert container.container_format == consult_dat.FORMAT_TCM_IK2_MPC555
    assert container.software_id == "74398"
    assert dec.key is None
    assert dec.checksum_report.mode == "tcm_mpc555_sum16"
    assert dec.checksum_report.valid
    assert dec.image[0x010000:0x010100] == bytes(app)


def test_tcm_ik2_m32r_encrypted_roundtrip(tmp_path: Path) -> None:
    key = 0x12345678
    # 0x010000..0x0100FF: valid M32R vector table + "M32186" marker + erased 0xFF tail
    app = bytearray(b"\xff" * 0x100)
    app[0:32] = struct.pack(
        ">8I",
        0x00010100,
        0x00011B28,
        0x00011BEC,
        0x00010100,
        0x00010100,
        0x00010100,
        0x00010A04,
        0x00010100,
    )
    app[0x20:0x30] = b"M32186          "

    dat = bytearray()
    dat.extend(_make_ik2_header(b" 75963"))
    dat.extend(_make_ik2_frame(0x80, 0x806000, consult_dat.encrypt_bytes(b"\x00" * 0x20, key)))
    for off in range(0, len(app), 0x20):
        enc = consult_dat.encrypt_bytes(bytes(app[off : off + 0x20]), key)
        dat.extend(_make_ik2_frame(0x81, 0x010000 + off, enc))

    p = tmp_path / "m32r_ik2.dat"
    p.write_bytes(bytes(dat))
    container, dec = consult_dat.convert_dat_file(p)
    assert container.container_format == consult_dat.FORMAT_TCM_IK2_M32R
    assert len(container.stub_frames) == 1
    assert dec.key == key
    assert dec.calibration_id == "M32186"
    assert dec.image[0x010000:0x010100] == bytes(app)


def test_tcm_rnds_7at_m32r_roundtrip(tmp_path: Path) -> None:
    key = 0x102FE734
    app = bytearray(b"\xff" * 0x180)
    app[0:32] = struct.pack(
        ">8I",
        0x00010100,
        0x000119D0,
        0x00011A94,
        0x00010100,
        0x00010100,
        0x00010100,
        0x00010A94,
        0x00010100,
    )
    app[0x80:0x94] = b"M32186          B134"

    hdr = bytearray(b"\xa1\x19\x00X187B" + b"\x00" * 28)
    hdr.append(sum(hdr) & 0xFF)
    dat = bytearray(hdr)
    for idx, (bank, addr) in enumerate([(0x82, 0x010000), (0x82, 0x010080), (0x81, 0x010100)]):
        chunk = bytes(app[idx * 0x80 : (idx + 1) * 0x80])
        enc = consult_dat.encrypt_bytes(chunk, key)
        rec = bytearray(
            b"\x80\x19\xfc\x88\x34"
            + bytes([bank, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF, 0x80])
            + enc
        )
        crc = consult_dat.crc16_x25(memoryview(rec)[4:])
        rec.extend(struct.pack("<H", crc))
        rec.append(sum(rec) & 0xFF)
        dat.extend(rec)

    p = tmp_path / "rnds_7at.dat"
    p.write_bytes(bytes(dat))
    container, dec = consult_dat.convert_dat_file(p)
    assert container.container_format == consult_dat.FORMAT_TCM_RNDS_M32R
    assert container.software_id == "X187B"
    assert dec.key == key
    assert dec.calibration_id == "M32186          B134"
    assert dec.image[0x010000:0x010180] == bytes(app)
