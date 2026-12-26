import unittest
from pathlib import Path

from romcore import rom_checksums

ROOT = Path(__file__).resolve().parents[3]
STOCKS = {
    "1ND0A": ROOT / "rom-images/23710-1ND0A/11ND0A-20260715-stock.bin",
    "1ND3B": ROOT / "rom-images/23710-1ND3B/11ND3B-20260715-stock.bin",
    "JU66B": ROOT / "rom-images/23710-JU66B/1JU66B-20261129-stock.bin",
    "JK00A": ROOT / "rom-images/23710-JK00A/1JK00A-20260804-stock.bin",
    "JK00C": ROOT / "rom-images/23710-JK00C/1JK00C-20260803-stock.bin",
    "JK00D": ROOT / "rom-images/23710-JK00D/1JK00D-20260726-stock.bin",
    "JK03A": ROOT / "rom-images/23710-JK03A/1JK03A-20260715-stock.bin",
    "JK03B": ROOT / "rom-images/23710-JK03B/1JK03B-20260804-stock.bin",
    "JK08A": ROOT / "rom-images/23710-JK08A/1JK08A-20260726-stock.bin",
    "JK78C": ROOT / "rom-images/23710-JK78C/1JK78C-20260715-stock.bin",
    "JL20A": ROOT / "rom-images/23710-JL20A/1JL20A-20261129-stock.bin",
}
EXPECTED = {
    "1ND0A": rom_checksums.ChecksumValues(
        sum16_a=0x2F52,
        sum16_b=0xB7DD,
        runtime_a_xor=0xE0F04D48,
        runtime_a_sum=0x7131B24A,
        runtime_b_sum=0x67923FA8,
        runtime_b_xor=0x78857C3A,
        extra=(("boot_sum16", 0xE629), ("vector_sum16", 0x41D8)),
    ),
    "1ND3B": rom_checksums.ChecksumValues(
        sum16_a=0x5DD1,
        sum16_b=0xB7DD,
        runtime_a_xor=0x5A01B3C1,
        runtime_a_sum=0xAB671F91,
        runtime_b_sum=0x67923FA8,
        runtime_b_xor=0x78857C3A,
        extra=(("boot_sum16", 0xE629), ("vector_sum16", 0x41D8)),
    ),
    "JU66B": rom_checksums.ChecksumValues(
        sum16_a=0xD5BB,
        sum16_b=0xB7DD,
        runtime_a_xor=0xBEA1A004,
        runtime_a_sum=0x567E07EE,
        runtime_b_sum=0x67923FA8,
        runtime_b_xor=0x78857C3A,
        extra=(("boot_sum16", 0xE629), ("vector_sum16", 0x41D8)),
    ),
    "JK00A": rom_checksums.ChecksumValues(
        sum16_a=0xECBD,
        sum16_b=0xEEE1,
        runtime_a_xor=0xBA979B43,
        runtime_a_sum=0x1E132E15,
        runtime_b_sum=0xAC399870,
        runtime_b_xor=0x07131670,
    ),
    "JK00C": rom_checksums.ChecksumValues(
        sum16_a=0xA02A,
        sum16_b=0xB095,
        runtime_a_xor=0xEBAEE2DD,
        runtime_a_sum=0x3BA6FCA3,
        runtime_b_sum=0xD38BA003,
        runtime_b_xor=0xDA585443,
    ),
    "JK00D": rom_checksums.ChecksumValues(
        sum16_a=0xD2C8,
        sum16_b=0xD962,
        runtime_a_xor=0xD1850CAA,
        runtime_a_sum=0x0B2CD270,
        runtime_b_sum=0xD396725D,
        runtime_b_xor=0xDA5E998D,
    ),
    "JK03A": rom_checksums.ChecksumValues(
        sum16_a=0xD58A,
        sum16_b=0xEEE1,
        runtime_a_xor=0xE93FB358,
        runtime_a_sum=0xD61BC71C,
        runtime_b_sum=0xAC399870,
        runtime_b_xor=0x07131670,
    ),
    "JK03B": rom_checksums.ChecksumValues(
        sum16_a=0x9A0A,
        sum16_b=0xEEE1,
        runtime_a_xor=0xFF15D54A,
        runtime_a_sum=0x2EC1B4D2,
        runtime_b_sum=0xAC399870,
        runtime_b_xor=0x07131670,
    ),
    "JK08A": rom_checksums.ChecksumValues(
        sum16_a=0x2CAE,
        sum16_b=0xEEE1,
        runtime_a_xor=0x47A28253,
        runtime_a_sum=0x094AA8CF,
        runtime_b_sum=0xAC399870,
        runtime_b_xor=0x07131670,
    ),
    "JK78C": rom_checksums.ChecksumValues(
        sum16_a=0x1F44,
        sum16_b=0xCCFA,
        runtime_a_xor=0xE1E877CF,
        runtime_a_sum=0x0AF99D87,
        runtime_b_sum=0x2BAC8C8C,
        runtime_b_xor=0xC83320EC,
    ),
    "JL20A": rom_checksums.ChecksumValues(
        sum16_a=0xA388,
        sum16_b=0x27F0,
        runtime_a_xor=0xD2C238F3,
        runtime_a_sum=0xB215B75B,
        runtime_b_sum=0xAB837046,
        runtime_b_xor=0x06F7C86A,
    ),
}


class RomChecksumsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stocks = {rom: path.read_bytes() for rom, path in STOCKS.items()}

    def test_registered_stock_values_match_firmware_contracts(self):
        for rom, stock in self.stocks.items():
            with self.subTest(rom=rom):
                layout = rom_checksums.layout_for_rom(rom)
                result = rom_checksums.require_valid(stock, layout, f"{rom} stock")
                self.assertEqual(result.stored, EXPECTED[rom])

    def test_member_specific_runtime_a_fields_are_not_conflated(self):
        jk00c = rom_checksums.layout_for_rom("JK00C")
        jk00d = rom_checksums.layout_for_rom("JK00D")
        self.assertEqual(jk00c.runtime_a_xor_field, 0x9798)
        self.assertEqual(jk00c.runtime_a_sum_field, 0x97A0)
        self.assertEqual(jk00d.runtime_a_xor_field, 0x97A8)
        self.assertEqual(jk00d.runtime_a_sum_field, 0x97B0)
        self.assertEqual(jk00c.runtime_b_end, jk00d.runtime_b_end)

    def test_jk78c_uses_its_exact_runtime_fields_and_b_boundary(self):
        layout = rom_checksums.layout_for_rom("JK78C")
        self.assertEqual(layout.runtime_a_xor_field, 0x93D4)
        self.assertEqual(layout.runtime_a_sum_field, 0x93DC)
        self.assertEqual(layout.runtime_b_end, 0x22604)
        self.assertEqual(
            layout.runtime_a_exclusions,
            frozenset({0x93D4, 0x93DC, 0x20000}),
        )

    def test_sh7059_layout_covers_both_firmware_verifiers(self):
        layout = rom_checksums.layout_for_rom("1ND0A")
        self.assertEqual(layout, rom_checksums.layout_for_rom("1ND3B"))
        self.assertEqual(len(layout.checksum_fields), 8)
        self.assertEqual(layout.runtime_b_end, 0x22950)
        self.assertEqual(layout.recalculation_order[0], "runtime_b")
        self.assertEqual(
            {domain.key for domain in layout.sum16_domains},
            {"sum16_a", "sum16_b", "boot_sum16", "vector_sum16"},
        )
        self.assertEqual(
            {domain.key for domain in layout.runtime32_domains},
            {"runtime_a", "runtime_b"},
        )
        self.assertEqual(
            layout.runtime_a_exclusions,
            frozenset({0x8200, 0x9610, 0x9618, 0x20000}),
        )

    def test_all_sh7059_layouts_declare_and_verify_runtime_b_first(self):
        layouts, _ = rom_checksums.load_registry()
        sh7059_layouts = {k: v for k, v in layouts.items() if k.startswith("sh7059_")}
        self.assertEqual(len(sh7059_layouts), 22)
        for key, layout in sh7059_layouts.items():
            with self.subTest(layout=key):
                self.assertEqual(layout.recalculation_order[0], "runtime_b")
                rt_b = next(d for d in layout.runtime32_domains if d.key == "runtime_b")
                self.assertEqual(
                    (rt_b.sum_field, rt_b.xor_field, rt_b.start), (0x20404, 0x20408, 0x2040C)
                )
                self.assertGreater(rt_b.end, 0x22000)

    def test_sh7059_lower_code_mutations_close_auxiliary_sum16_fields(self):
        layout = rom_checksums.layout_for_rom("1ND0A")
        changed = bytearray(self.stocks["1ND0A"])
        changed[0x1000] ^= 0x55
        changed[0x6500] ^= 0xAA
        fixed = rom_checksums.recalculate(changed, layout)
        self.assertTrue(rom_checksums.verify(fixed, layout).valid)
        self.assertNotEqual(fixed[0x5FFE:0x6000], changed[0x5FFE:0x6000])
        self.assertNotEqual(fixed[0x6EFE:0x6F00], changed[0x6EFE:0x6F00])

    def test_1ek7a_read_reproduces_calibration_and_application_checksums(self):
        stock = (ROOT / "rom-images/23710-1EK7A/11EK7A-20261122-stock.bin").read_bytes()
        layout = rom_checksums.layout_for_rom("1EK7A")
        result = rom_checksums.verify(stock, layout)
        self.assertEqual(result.stored.sum16_a, 0x99C0)
        self.assertEqual(result.stored.sum16_b, 0x020D)
        self.assertEqual(result.stored.boot_sum16, 0x93D6)
        self.assertEqual(result.stored.runtime_a_xor, 0x3A58C08F)
        self.assertEqual(result.stored.runtime_a_sum, 0xFC0CEBF1)
        self.assertEqual(result.stored.vector_sum16, 0x7C56)
        self.assertEqual(result.calculated.vector_sum16, 0x73DA)
        self.assertEqual(result.mismatches, ("vector_sum16",))
        with self.assertRaisesRegex(rom_checksums.ChecksumError, "vector_sum16"):
            rom_checksums.require_valid(stock, layout)
        fixed = rom_checksums.recalculate(stock, layout)
        self.assertEqual(fixed, stock[:0x6EFE] + b"\x73\xda" + stock[0x6F00:])
        self.assertTrue(rom_checksums.verify(fixed, layout).valid)

        edited = bytearray(stock)
        edited[0x9000] ^= 1
        result = rom_checksums.verify(edited, layout)
        self.assertEqual(
            set(result.mismatches),
            {
                "sum16_a",
                "runtime_a_xor",
                "runtime_a_sum",
                "vector_sum16",
            },
        )
        fixed = rom_checksums.recalculate(edited, layout)
        self.assertTrue(rom_checksums.verify(fixed, layout).valid)
        self.assertEqual(fixed[0x9000], edited[0x9000])

    def test_1ek7a_build_preserves_the_exact_stock_prefix(self):
        stock = (ROOT / "rom-images/23710-1EK7A/11EK7A-20261122-stock.bin").read_bytes()
        layout = rom_checksums.layout_for_rom("1EK7A", for_build=True)
        self.assertEqual(rom_checksums.require_valid(stock, layout).retained, ("vector_sum16",))

        edited = bytearray(stock)
        edited[0x9000] ^= 1
        with self.assertRaisesRegex(rom_checksums.ChecksumError, "runtime_a"):
            rom_checksums.require_valid(edited, layout)
        fixed = rom_checksums.recalculate(edited, layout)
        self.assertEqual(fixed[:0x8200], stock[:0x8200])
        self.assertEqual(fixed[0x9000], edited[0x9000])
        self.assertTrue(rom_checksums.require_valid(fixed, layout).valid)

        edited = bytearray(fixed)
        edited[0x6401] += 1
        edited[0x6403] -= 1
        self.assertEqual(
            rom_checksums.calculate_values(edited, layout),
            rom_checksums.calculate_values(fixed, layout),
        )
        for check in (rom_checksums.require_valid, rom_checksums.recalculate):
            with (
                self.subTest(check=check.__name__),
                self.assertRaisesRegex(rom_checksums.ChecksumError, "bytes below 0x8200"),
            ):
                check(edited, layout)

    def test_1pn5a_cluster_reproduces_checksums_and_stock_prefixes(self):
        cases = (
            (
                "1PN5A",
                "rom-images/23710-1PN5A/11PN5A-20261129-stock.bin",
                0x725F,
                0x620F,
                0x93D6,
                0xF0D0F622,
                0xB06EDDDA,
                0x7C56,
                0x85AD,
            ),
            (
                "1PN5B",
                "rom-images/23710-1PN5B/11PN5B-20261129-stock.bin",
                0xFBAF,
                0x620F,
                0x93D6,
                0x7F78ED7D,
                0x3875D779,
                0x7C56,
                0xAFF1,
            ),
            (
                "1PP9A",
                "rom-images/23710-1PP9A/11PP9A-20261129-stock.bin",
                0x3A31,
                0x620F,
                0x93D6,
                0xED7B9C93,
                0x04F91BB7,
                0x7C56,
                0xAB92,
            ),
        )
        for rom, rel, s_a, s_b, boot, rxor, rsum, v_st, v_calc in cases:
            with self.subTest(rom=rom):
                stock = (ROOT / rel).read_bytes()
                layout = rom_checksums.layout_for_rom(rom)
                result = rom_checksums.verify(stock, layout)
                self.assertEqual(result.stored.sum16_a, s_a)
                self.assertEqual(result.stored.sum16_b, s_b)
                self.assertEqual(result.stored.boot_sum16, boot)
                self.assertEqual(result.stored.runtime_a_xor, rxor)
                self.assertEqual(result.stored.runtime_a_sum, rsum)
                self.assertEqual(result.stored.vector_sum16, v_st)
                self.assertEqual(result.calculated.vector_sum16, v_calc)
                self.assertEqual(result.mismatches, ("vector_sum16",))

                build_layout = rom_checksums.layout_for_rom(rom, for_build=True)
                self.assertEqual(
                    rom_checksums.require_valid(stock, build_layout).retained,
                    ("vector_sum16",),
                )
                edited = bytearray(stock)
                edited[0x9000] ^= 1
                fixed = rom_checksums.recalculate(edited, build_layout)
                self.assertEqual(fixed[:0x8200], stock[:0x8200])
                self.assertTrue(rom_checksums.require_valid(fixed, build_layout).valid)

    def test_1bu4a_cluster_reproduces_all_five_checksum_domains(self):
        cases = (
            (
                "1BU4A",
                "rom-images/23710-1BU4A/11BU4A-20261129-stock.bin",
                0x51E2,
                0x1C34,
                0x0B3C,
                0x39F4,
                0x1A70ED40,
                0xA4C0C824,
            ),
            (
                "1BU5A",
                "rom-images/23710-1BU5A/11BU5A-20261129-stock.bin",
                0x670D,
                0x1C34,
                0x0B3C,
                0x39F4,
                0x51191D59,
                0x326291B7,
            ),
            (
                "1WW2A",
                "rom-images/23710-1WW2A/11WW2A-20261129-stock.bin",
                0x2D18,
                0x1C34,
                0x0B3C,
                0x39F4,
                0x69479014,
                0x1A14C794,
            ),
            (
                "1WW3A",
                "rom-images/23710-1WW3A/11WW3A-20261129-stock.bin",
                0x20FB,
                0x1C34,
                0x0B3C,
                0x39F4,
                0x1CA0CA71,
                0x8D4C5773,
            ),
            (
                "1MH2A",
                "rom-images/23710-1MH2A/11MH2A-20261129-stock.bin",
                0xE3F6,
                0x4BA1,
                0xB1F7,
                0x18F7,
                0x6983EEC9,
                0xEEB6B35D,
            ),
        )
        for rom, rel, s_a, s_b, boot, vec, rxor, rsum in cases:
            with self.subTest(rom=rom):
                stock = (ROOT / rel).read_bytes()
                layout = rom_checksums.layout_for_rom(rom)
                result = rom_checksums.verify(stock, layout)
                self.assertTrue(result.valid)
                self.assertEqual(result.mismatches, ())
                self.assertEqual(result.stored.sum16_a, s_a)
                self.assertEqual(result.stored.sum16_b, s_b)
                self.assertEqual(result.stored.boot_sum16, boot)
                self.assertEqual(result.stored.vector_sum16, vec)
                self.assertEqual(result.stored.runtime_a_xor, rxor)
                self.assertEqual(result.stored.runtime_a_sum, rsum)

                edited = bytearray(stock)
                edited[0x9000] ^= 1
                fixed = rom_checksums.recalculate(edited, layout)
                self.assertEqual(fixed[:0x8200], stock[:0x8200])
                self.assertTrue(rom_checksums.verify(fixed, layout).valid)

    def test_1ww3b_and_1my2a_clusters_reproduce_checksums_and_stock_prefixes(self):
        cases = (
            (
                "1WW3B",
                "rom-images/23710-1WW3B/11WW3B-20261129-stock.bin",
                0x2D36,
                0x1F70,
                0x93D6,
                0xF7196818,
                0x4D6E603E,
                0x7C56,
                0xD88E,
            ),
            (
                "3EV2A",
                "rom-images/23710-3EV2A/13EV2A-20261129-stock.bin",
                0x036D,
                0x1F70,
                0x93D6,
                0x357C845A,
                0x66338542,
                0x7C56,
                0x2C15,
            ),
            (
                "3EV3A",
                "rom-images/23710-3EV3A/13EV3A-20261129-stock.bin",
                0x2F1D,
                0x1F70,
                0x93D6,
                0xB6DB287F,
                0x4F2A9F61,
                0x7C56,
                0xF81F,
            ),
            (
                "1MY2A",
                "rom-images/23710-1MY2A/11MY2A-20261129-stock.bin",
                0xC57A,
                0x7FB1,
                0x93D6,
                0xEAA2E809,
                0x87145199,
                0x7C56,
                0x85F7,
            ),
            (
                "1MY3A",
                "rom-images/23710-1MY3A/11MY3A-20261129-stock.bin",
                0xC0FE,
                0x7FB1,
                0x93D6,
                0x4838FE24,
                0xB14D6B56,
                0x7C56,
                0x95CA,
            ),
            (
                "1NK6A",
                "rom-images/23710-1NK6A/11NK6A-20261129-stock.bin",
                0x7C17,
                0xD9C9,
                0x93D6,
                0xE772BD83,
                0x629F2C77,
                0x7C56,
                0x6C5A,
            ),
        )
        for rom, rel, s_a, s_b, boot, rxor, rsum, v_st, v_calc in cases:
            with self.subTest(rom=rom):
                stock = (ROOT / rel).read_bytes()
                layout = rom_checksums.layout_for_rom(rom)
                result = rom_checksums.verify(stock, layout)
                self.assertEqual(result.stored.sum16_a, s_a)
                self.assertEqual(result.stored.sum16_b, s_b)
                self.assertEqual(result.stored.boot_sum16, boot)
                self.assertEqual(result.stored.runtime_a_xor, rxor)
                self.assertEqual(result.stored.runtime_a_sum, rsum)
                self.assertEqual(result.stored.vector_sum16, v_st)
                self.assertEqual(result.calculated.vector_sum16, v_calc)
                self.assertEqual(result.mismatches, ("vector_sum16",))

                build_layout = rom_checksums.layout_for_rom(rom, for_build=True)
                self.assertEqual(
                    rom_checksums.require_valid(stock, build_layout).retained,
                    ("vector_sum16",),
                )
                edited = bytearray(stock)
                edited[0x9000] ^= 1
                fixed = rom_checksums.recalculate(edited, build_layout)
                self.assertEqual(fixed[:0x8200], stock[:0x8200])
                self.assertTrue(rom_checksums.require_valid(fixed, build_layout).valid)

    def test_1ca4a_cluster_reproduces_all_four_checksum_domains(self):
        cases = (
            (
                "1CA4A",
                "rom-images/23710-1CA4A/11CA4A-20261129-stock.bin",
                0x3A83,
                0xD72D,
                0x2B7DC69B,
                0x9605E1DB,
                0x0AF7562F,
                0xB4420D25,
            ),
            (
                "1CA5A",
                "rom-images/23710-1CA5A/11CA5A-20261129-stock.bin",
                0x663B,
                0xD72D,
                0xD175206A,
                0x841689C2,
                0x0AF7562F,
                0xB4420D25,
            ),
            (
                "1CJ0A",
                "rom-images/23710-1CJ0A/11CJ0A-20261129-stock.bin",
                0x5C53,
                0xD72D,
                0xE2703796,
                0xEF3A05A4,
                0x0AF7562F,
                0xB4420D25,
            ),
            (
                "1CJ1A",
                "rom-images/23710-1CJ1A/11CJ1A-20261129-stock.bin",
                0xF566,
                0xD72D,
                0x651D1AF2,
                0x702B1E38,
                0x0AF7562F,
                0xB4420D25,
            ),
            (
                "1CL0A",
                "rom-images/23710-1CL0A/11CL0A-20261129-stock.bin",
                0x4E4A,
                0xD72D,
                0xAC7D887E,
                0xC50F1B4A,
                0x0AF7562F,
                0xB4420D25,
            ),
            (
                "1NB0A",
                "rom-images/23710-1NB0A/11NB0A-20261129-stock.bin",
                0xF27E,
                0x8961,
                0x7570BE3C,
                0x854F172E,
                0x5D64C744,
                0x0A6828D2,
            ),
            (
                "1NB0B",
                "rom-images/23710-1NB0B/11NB0B-20261129-stock.bin",
                0xF6BC,
                0x8961,
                0xE8ADD291,
                0xEB306FA3,
                0x5D64C744,
                0x0A6828D2,
            ),
            (
                "1BF0A",
                "rom-images/23710-1BF0A/11BF0A-20261129-stock.bin",
                0x3542,
                0xDA4F,
                0xAE7694FD,
                0x68A86F29,
                0x75C9907D,
                0x76A8F083,
            ),
            (
                "1BF2A",
                "rom-images/23710-1BF2A/11BF2A-20261129-stock.bin",
                0xB9BE,
                0xDA4F,
                0x4913CE34,
                0x81892E9C,
                0x75C9907D,
                0x76A8F083,
            ),
            (
                "1BA0A",
                "rom-images/23710-1BA0A/11BA0A-20261129-stock.bin",
                0x366E,
                0x993D,
                0x37390FB2,
                0x8D952914,
                0x9F2B773F,
                0x2CAC8325,
            ),
            (
                "1CJ0C",
                "rom-images/23710-1CJ0C/11CJ0C-20261129-stock.bin",
                0x4331,
                0x5D0D,
                0x549B3F4C,
                0x50341DB8,
                0x0AFA1F46,
                0xB440CC3C,
            ),
            (
                "1CJ1B",
                "rom-images/23710-1CJ1B/11CJ1B-20261129-stock.bin",
                0x7AC6,
                0x5CE0,
                0xC6F1DA1C,
                0xE4DC1E52,
                0x0AF9FF56,
                0xB440A824,
            ),
            (
                "JK71B",
                "rom-images/23710-JK71B/1JK71B-20261129-stock.bin",
                0x85B7,
                0x754A,
                0xD544B7D6,
                0xC6055188,
                0x0603EC0B,
                0x1B7E01B3,
            ),
            (
                "JK75C",
                "rom-images/23710-JK75C/1JK75C-20261129-stock.bin",
                0xD353,
                0x2166,
                0x8D84C4EF,
                0x1CCA9409,
                0x5E31CE66,
                0x3B6A82D4,
            ),
            (
                "1NH0C",
                "rom-images/23710-1NH0C/11NH0C-20261129-stock.bin",
                0xF6D2,
                0xF259,
                0xD839974B,
                0xD97C62D3,
                0xD7DFFA04,
                0xB4ED4468,
            ),
            (
                "1NH1C",
                "rom-images/23710-1NH1C/11NH1C-20261129-stock.bin",
                0x3FD7,
                0xF259,
                0x3E501164,
                0x3A1E369C,
                0xD7DFFA04,
                0xB4ED4468,
            ),
            (
                "1UV1B",
                "rom-images/23710-1UV1B/11UV1B-20261129-stock.bin",
                0xC333,
                0xF259,
                0x550E4A3C,
                0xB150D950,
                0xD7DFFA04,
                0xB4ED4468,
            ),
            (
                "1NH0D",
                "rom-images/23710-1NH0D/11NH0D-20261129-stock.bin",
                0xB56B,
                0x65D2,
                0x0CCE6125,
                0x036E5209,
                0xD7E40572,
                0xB4E8142A,
            ),
            (
                "1NF2D",
                "rom-images/23710-1NF2D/11NF2D-20261129-stock.bin",
                0xB701,
                0xA097,
                0x2F72E174,
                0x0B08970E,
                0xD7E1655A,
                0xB4EE9AD6,
            ),
            (
                "1MB6A",
                "rom-images/23710-1MB6A/11MB6A-20261129-stock.bin",
                0x24D3,
                0x6D35,
                0xF9B86AC2,
                0xF38EA352,
                0xD7C3CA24,
                0xB4C4A9C8,
            ),
        )
        for rom, rel, s_a, s_b, rxor, rsum, rbsum, rbxor in cases:
            with self.subTest(rom=rom):
                stock = (ROOT / rel).read_bytes()
                layout = rom_checksums.layout_for_rom(rom)
                result = rom_checksums.verify(stock, layout)
                self.assertTrue(result.valid)
                self.assertEqual(result.mismatches, ())
                self.assertEqual(result.stored.sum16_a, s_a)
                self.assertEqual(result.stored.sum16_b, s_b)
                self.assertEqual(result.stored.runtime_a_xor, rxor)
                self.assertEqual(result.stored.runtime_a_sum, rsum)
                self.assertEqual(result.stored.runtime_b_sum, rbsum)
                self.assertEqual(result.stored.runtime_b_xor, rbxor)

                edited = bytearray(stock)
                edited[0x9000] ^= 1
                fixed = rom_checksums.recalculate(edited, layout)
                self.assertTrue(rom_checksums.verify(fixed, layout).valid)

    def test_each_layout_recalculates_only_its_checksum_fields(self):
        for rom, stock in self.stocks.items():
            with self.subTest(rom=rom):
                layout = rom_checksums.layout_for_rom(rom)
                changed = bytearray(stock)
                changed[0x8725] ^= 0x01
                changed[0x09A1A] ^= 0x12
                changed[0xDE900] ^= 0x34
                self.assertFalse(rom_checksums.verify(changed, layout).valid)
                fixed = rom_checksums.recalculate(changed, layout)
                self.assertTrue(rom_checksums.verify(fixed, layout).valid)
                permitted = rom_checksums.checksum_byte_offsets(layout)
                actual = {
                    offset
                    for offset, (before, after) in enumerate(zip(changed, fixed, strict=True))
                    if before != after
                }
                self.assertLessEqual(actual, permitted)
                for offset in (0x8725, 0x09A1A, 0xDE900):
                    self.assertEqual(fixed[offset], changed[offset])

    def test_unknown_rom_is_rejected(self):
        with self.assertRaisesRegex(rom_checksums.ChecksumError, "no checksum layout"):
            rom_checksums.layout_for_rom("UNKNOWN")


if __name__ == "__main__":
    unittest.main()
