import io
import json
import struct
import unittest
from contextlib import redirect_stdout

from romcore import rom_checksums, rom_homology

from tools import rom_triage


def _put_u16(buf: bytearray, off: int, value: int) -> None:
    buf[off : off + 2] = struct.pack(">H", value & 0xFFFF)


def _put_u32(buf: bytearray, off: int, value: int) -> None:
    buf[off : off + 4] = struct.pack(">I", value & 0xFFFFFFFF)


def _build_synthetic_sh7058(xor_off=0x96D4, sum_off=0x96DC, rtb_end=0x20800) -> bytearray:
    data = bytearray(b"\x11\x22\x33\x44" * (rom_triage.SH7058_SIZE // 4))
    data[0x6F00:0x6F05] = b"12345"
    data[0x6F09:0x6F14] = b"7MFKTEST1\x00\x00"
    data[0x8204:0x820F] = b"1TESTA00000"
    # Populate runtime_b
    acc_sum = 0
    acc_xor = 0
    for off in range(0x2040C, rtb_end, 4):
        w = int.from_bytes(data[off : off + 4], "big")
        acc_sum = (acc_sum + w) & 0xFFFFFFFF
        acc_xor ^= w
    _put_u32(data, 0x20404, acc_sum)
    _put_u32(data, 0x20408, acc_xor)
    # Populate runtime_a (sh7058: start=0x8204, excl={0x20000, xor_off, sum_off})
    _put_u32(data, xor_off, 0)
    _put_u32(data, sum_off, 0)
    _put_u32(data, 0x20000, 0)
    rx = 0
    rs = 0
    for off in range(0x8204, rom_triage.SH7058_SIZE, 4):
        if off in (xor_off, sum_off, 0x20000):
            continue
        w = int.from_bytes(data[off : off + 4], "big")
        rx ^= w
        rs = (rs + w) & 0xFFFFFFFF
    _put_u32(data, xor_off, rx)
    _put_u32(data, sum_off, rs)
    # Populate sum16_a and sum16_b
    _put_u16(data, 0x8200, rom_triage._sum16(bytes(data), 0x8202, 0x20000))
    _put_u16(data, 0x20000, rom_triage._sum16(bytes(data), 0x20002, rom_triage.SH7058_SIZE))
    return data


def _build_synthetic_sh7059(
    xor_off=0x9610, sum_off=0x9618, swid=b"8FZ3TEST1", break_vec=False, rtb_end=0x20800
) -> bytearray:
    data = bytearray(b"\x55\x66\x77\x88" * (rom_triage.SH7059_SIZE // 4))
    data[0x6F00:0x6F05] = b"12345"
    data[0x6F09 : 0x6F09 + len(swid)] = swid
    data[0x6F09 + len(swid) : 0x6F14] = b"\x00" * (11 - len(swid))
    data[0x8204:0x820F] = b"11TSTA00000"
    acc_sum = 0
    acc_xor = 0
    for off in range(0x2040C, rtb_end, 4):
        w = int.from_bytes(data[off : off + 4], "big")
        acc_sum = (acc_sum + w) & 0xFFFFFFFF
        acc_xor ^= w
    _put_u32(data, 0x20404, acc_sum)
    _put_u32(data, 0x20408, acc_xor)
    _put_u32(data, xor_off, 0)
    _put_u32(data, sum_off, 0)
    _put_u32(data, 0x8200, 0)
    _put_u32(data, 0x20000, 0)
    rx = 0
    rs = 0
    for off in range(0x8200, rom_triage.SH7059_SIZE, 4):
        if off in (0x8200, xor_off, sum_off, 0x20000):
            continue
        w = int.from_bytes(data[off : off + 4], "big")
        rx ^= w
        rs = (rs + w) & 0xFFFFFFFF
    _put_u32(data, xor_off, rx)
    _put_u32(data, sum_off, rs)
    _put_u16(data, 0x8200, rom_triage._sum16(bytes(data), 0x8202, 0x20000))
    _put_u16(data, 0x20000, rom_triage._sum16(bytes(data), 0x20002, rom_triage.SH7059_SIZE))
    _put_u16(data, 0x5FFE, rom_triage._sum16(bytes(data), 0x0000, 0x5FFE))
    vec = rom_triage._sum16(bytes(data), 0x6000, 0x8200, frozenset({0x6EFE}))
    _put_u16(data, 0x6EFE, (vec ^ 0x1234) if break_vec else vec)
    return data


class RomTriageUnitTest(unittest.TestCase):
    def test_synthetic_sh7058_checksum_audit_and_corruption(self):
        data = _build_synthetic_sh7058()
        audit = rom_triage.audit_checksums(bytes(data), ("7MFKTEST1",))
        self.assertTrue(audit.valid)
        self.assertEqual(audit.runtime_a_variant, "sh7058")
        self.assertEqual((audit.runtime_a_xor_field, audit.runtime_a_sum_field), (0x96D4, 0x96DC))
        self.assertEqual(audit.runtime_b_end, 0x20800)

        broken = bytearray(data)
        broken[0x10000] ^= 0xFF
        bad = rom_triage.audit_checksums(bytes(broken), ("7MFKTEST1",))
        self.assertFalse(bad.valid)
        self.assertIn("sum16_a", bad.failures)
        self.assertIn("runtime_a", bad.failures)

    def test_synthetic_sh7059_checksum_and_retained_vector_sum16(self):
        data = _build_synthetic_sh7059()
        audit = rom_triage.audit_checksums(bytes(data), ("8FZ3TEST1",))
        self.assertTrue(audit.valid)
        self.assertEqual(audit.runtime_a_variant, "sh7059")
        self.assertEqual((audit.runtime_a_xor_field, audit.runtime_a_sum_field), (0x9610, 0x9618))
        self.assertFalse(audit.vector_sum16_retained)

        broken_vec = _build_synthetic_sh7059(swid=b"8FZ3TEST1", break_vec=True)
        bad = rom_triage.audit_checksums(bytes(broken_vec), ("8FZ3TEST1",))
        self.assertFalse(bad.valid)
        self.assertEqual(bad.failures, ("vector_sum16",))

        retained_vec = _build_synthetic_sh7059(swid=b"2FZ35YN21", break_vec=True)
        ok = rom_triage.audit_checksums(bytes(retained_vec), ("2FZ35YN21",))
        self.assertTrue(ok.valid)
        self.assertTrue(ok.vector_sum16_retained)

    def test_synthetic_sh7059_runtime_a_16_byte_stride(self):
        for xor_off, sum_off in ((0x9AC4, 0x9AD4), (0x9AD4, 0x9AC4)):
            with self.subTest(xor_off=hex(xor_off), sum_off=hex(sum_off)):
                data = _build_synthetic_sh7059(xor_off=xor_off, sum_off=sum_off, swid=b"8VQVC2N3")
                audit = rom_triage.audit_checksums(bytes(data), ("8VQVC2N3",))
                self.assertTrue(audit.valid, f"unexpected failures: {audit.failures}")
                self.assertEqual(audit.runtime_a_variant, "sh7059")
                self.assertEqual(
                    (audit.runtime_a_xor_field, audit.runtime_a_sum_field),
                    (xor_off, sum_off),
                )

    def test_decode_hieolpg(self):
        buf = bytearray(0x7040)
        self.assertIsNone(rom_triage._decode_hieolpg(bytes(buf)))
        buf[0x7020:0x702E] = b"HIEOLPG\x01\x11\x08\x09\x06\x58\x5c"
        self.assertEqual(rom_triage._decode_hieolpg(bytes(buf)), "2011-08-09 06:58")

    def test_measure_interp_relocation_finds_relocated_kernel(self):
        kernel = bytes(
            (i * 37 + 13) & 0xFF
            for i in range(rom_triage.KERNEL_SPAN + rom_triage.KERNEL_WINDOW_SIZE)
        )
        windows = tuple(
            kernel[off : off + rom_triage.KERNEL_WINDOW_SIZE]
            for off in range(0, rom_triage.KERNEL_SPAN, rom_triage.KERNEL_STRIDE)
        )
        prefilter = tuple(
            kernel[off : off + 16] for off in range(0, rom_triage.KERNEL_SPAN + 16, 16)
        )
        anchor = rom_triage.AnchorEntry(
            rom="SRC",
            layout="src",
            mcu="SH7058",
            size=0x30000,
            data=b"",
            code_sha256="0" * 64,
            code_windows=(),
            code_window_set=frozenset(),
            kernels=((0x21000, False, windows, prefilter),),
        )
        target = bytearray(0x30000)
        target[0x24200 : 0x24200 + len(kernel)] = kernel
        rel = rom_triage.measure_interp_relocation(bytes(target), anchor, code_start=0x20000)
        assert rel is not None
        self.assertEqual(rel.matched_kernels, 1)
        self.assertEqual(rel.min_windows, 128)
        self.assertEqual(rel.kernels[0].candidate_target, 0x24200)

        empty = rom_triage.measure_interp_relocation(bytes(0x30000), anchor, code_start=0x20000)
        assert empty is not None
        self.assertEqual(empty.matched_kernels, 0)
        self.assertIsNone(empty.kernels[0].candidate_target)

    def test_classify_branch_rules(self):
        ok_cs = rom_triage.ChecksumAudit(
            True, True, None, None, False, "sh7058", 0x96D4, 0x96DC, 0x2259C, True, ()
        )
        bad_cs = rom_triage.ChecksumAudit(
            False, True, None, None, False, None, None, None, None, False, ("sum16_a",)
        )
        ok_dtc = rom_triage.DtcProbe(True, 0x1C000, 200, 40, 10, None)
        bad_dtc = rom_triage.DtcProbe(False, None, None, None, None, "no descriptor table found")
        full_interp = rom_triage.InterpRelocation("JK08A", "7mfk", 13, 13, 80, 128, ())
        no_interp = rom_triage.InterpRelocation("JK08A", "7mfk", 0, 13, 0, 0, ())

        self.assertEqual(rom_triage.classify_branch("unknown", ok_cs, None, None, ok_dtc)[0], "E")
        self.assertEqual(
            rom_triage.classify_branch("SH7058", bad_cs, None, full_interp, ok_dtc)[0], "E"
        )
        self.assertEqual(
            rom_triage.classify_branch("SH7058", ok_cs, None, full_interp, bad_dtc)[0], "E"
        )
        self.assertEqual(
            rom_triage.classify_branch(
                "SH7058",
                ok_cs,
                rom_triage.AnchorHomology("JK08A", "7mfk", True, True, 1.0, 1.0, 1.0),
                full_interp,
                ok_dtc,
            )[0],
            "A",
        )
        self.assertEqual(
            rom_triage.classify_branch(
                "SH7058",
                ok_cs,
                rom_triage.AnchorHomology("JK08A", "7mfk", False, False, 0.87, 0.87, 0.87),
                full_interp,
                ok_dtc,
            )[0],
            "B",
        )
        self.assertEqual(
            rom_triage.classify_branch(
                "SH7058",
                ok_cs,
                rom_triage.AnchorHomology("JK08A", "7mfk", False, False, 0.20, 0.20, 0.20),
                full_interp,
                ok_dtc,
            )[0],
            "C",
        )
        self.assertEqual(
            rom_triage.classify_branch(
                "SH7058",
                ok_cs,
                rom_triage.AnchorHomology("JK08A", "7mfk", False, False, 0.01, 0.01, 0.01),
                no_interp,
                ok_dtc,
            )[0],
            "D",
        )

    def test_registered_roms_checksum_discovery_matches_registry(self):
        images = rom_homology.load_images()
        for label, img in images.items():
            swids = rom_triage._extract_software_ids(img.data)
            audit = rom_triage.audit_checksums(img.data, swids)
            layout = rom_checksums.layout_for_rom(label)
            with self.subTest(rom=label):
                self.assertTrue(audit.valid, f"{label}: {audit.failures}")
                self.assertEqual(audit.runtime_a_xor_field, layout.runtime_a_xor_field)
                self.assertEqual(audit.runtime_a_sum_field, layout.runtime_a_sum_field)
                self.assertEqual(audit.runtime_b_end, layout.runtime_b_end)
                app_swid = rom_homology.extract_app_software_id(img.data)
                self.assertIsNotNone(app_swid, f"{label}: missing DATABASE-0x11 app SWID")

    def test_cli_json_smoke_on_single_registered_rom(self):
        target = rom_homology.ROM_DIR / "23710-JK08A" / "1JK08A-20260726-stock.bin"
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rom_triage.main([str(target), "--no-homology", "--no-interp", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["ecuid"], "1JK08A")
        self.assertEqual(parsed[0]["app_software_id"], "7MFKAVN86")
        self.assertTrue(parsed[0]["checksum"]["valid"])
        self.assertTrue(parsed[0]["dtc"]["ok"])

    def test_sh705828n_roms_pass_dtc_probe_and_leave_branch_e(self):
        cases = (
            ("1NH0C", "23710-1NH0C/11NH0C-20261129-stock.bin", 0x1227C),
            ("1NH1C", "23710-1NH1C/11NH1C-20261129-stock.bin", 0x1227C),
            ("1UV1B", "23710-1UV1B/11UV1B-20261129-stock.bin", 0x1227C),
            ("1MB6A", "23710-1MB6A/11MB6A-20261129-stock.bin", 0x1227C),
            ("1NH0D", "23710-1NH0D/11NH0D-20261129-stock.bin", 0x12880),
            ("1NF2D", "23710-1NF2D/11NF2D-20261129-stock.bin", 0x12880),
        )
        for rom, relpath, expected_start in cases:
            with self.subTest(rom=rom):
                data = (rom_homology.ROM_DIR / relpath).read_bytes()
                probe = rom_triage.probe_dtc(data)
                self.assertTrue(probe.ok, f"{rom}: {probe.error}")
                self.assertEqual(probe.descriptor_start, expected_start)
                self.assertEqual(probe.record_count, 294)
                self.assertEqual(probe.carried_count, 47)
                self.assertEqual(probe.omitted_count, 1)


if __name__ == "__main__":
    unittest.main()
