import tomllib
import unittest
from collections import defaultdict
from pathlib import Path

from kb import api as kb_api

ROOT = Path(__file__).resolve().parents[3]
HARDWARE = ROOT / "patches" / "hardware-results.toml"


class SiliconGroundingTest(unittest.TestCase):
    """Only a recorded hardware result establishes silicon behavior."""

    @classmethod
    def setUpClass(cls):
        with HARDWARE.open("rb") as source:
            cls.hardware = tomllib.load(source)

    def resolve(self, dotted):
        node = self.hardware
        for part in dotted.split("."):
            self.assertIsInstance(node, dict, dotted)
            self.assertIn(part, node, dotted)
            node = node[part]
        return node

    def test_every_silicon_claim_names_a_passing_hardware_result(self):
        claims = kb_api.silicon_claims()
        self.assertTrue(claims)
        by_group: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        for claim in claims:
            group = (claim["meaning"], claim["claim"], claim["supports"])
            keys = claim["hardware_keys"]
            by_group[group].update(keys)
            if claim["layout"] == "7mfk":
                with self.subTest(subject=claim["subject"], prop=claim["claim"]):
                    self.assertTrue(keys)
            for key in keys:
                with self.subTest(subject=claim["subject"], prop=claim["claim"], key=key):
                    result = self.resolve(key)
                    self.assertEqual(result.get("hardware_status"), "pass")
        for (meaning, prop, supports), keys in sorted(by_group.items()):
            with self.subTest(meaning=meaning, prop=prop, supports=supports):
                self.assertTrue(keys)
                for key in sorted(keys):
                    result = self.resolve(key)
                    self.assertEqual(result.get("hardware_status"), "pass")


if __name__ == "__main__":
    unittest.main()
