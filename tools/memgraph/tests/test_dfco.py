import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ROM = ROOT / "rom-images" / "23710-JK08A" / "1JK08A-20260726-stock.bin"


class DfcoContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rom = ROM.read_bytes()

    def test_stock_restore_classifier_constants(self):
        self.assertEqual(self.rom[0x8B3F], 0x18)
        self.assertEqual(self.rom[0x8B3F] & 0x80, 0)
        self.assertEqual(self.rom[0x870C], 0x44)
        self.assertEqual(self.rom[0x870C] & 0x80, 0)
        self.assertEqual(self.rom[0x85FA], 4)
        self.assertEqual(self.rom[0x8A3A], 42)
        self.assertEqual(self.rom[0x8A3F], 48)


if __name__ == "__main__":
    unittest.main()
