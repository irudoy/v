import csv
import hashlib
from pathlib import Path
import re
import unittest

import pytest

from tools import rom_homology


def build_image(label, calibration, first="", second=""):
    """Compose a synthetic flash image carrying the given identity strings."""

    data = bytearray(b"\xff" * 0x9000)
    data[
        rom_homology.CALIBRATION_OFFSET : rom_homology.CALIBRATION_OFFSET
        + rom_homology.IDENTITY_WIDTH
    ] = calibration.encode("ascii").ljust(rom_homology.IDENTITY_WIDTH, b"\x00")
    for value, (marker_offset, marker, offset) in zip(
        (first, second), rom_homology.IDENTITY_BLOCKS
    ):
        if not value:
            continue
        data[marker_offset : marker_offset + len(marker)] = marker
        data[offset : offset + rom_homology.IDENTITY_WIDTH] = value.encode(
            "ascii"
        ).ljust(rom_homology.IDENTITY_WIDTH, b"\x00")
    return rom_homology.Image(
        label=label,
        path=Path(f"{label}.bin"),
        registry_path=f"{label}/{label}-20260101-stock.bin",
        sha256="0" * 64,
        data=bytes(data),
    )


ROOT = Path(__file__).resolve().parents[2]
ROMDIR = ROOT / "rom-images"
PART_RE = re.compile(r"23710-[A-Z0-9]+")
BIN_RE = re.compile(
    r"[A-Z0-9]+-[0-9]{8}-(?:stock|[a-z0-9]+(?:-[a-z0-9]+)*)\.bin"
)


class RomImagesLayoutTest(unittest.TestCase):
    def test_root_contains_only_part_directories_and_manifests(self):
        allowed_files = {
            "README.md",
            "homology.csv",
            "homology.toml",
            "new-rom-intake.md",
            "roms.csv",
            "support-matrix.md",
        }
        for path in ROMDIR.iterdir():
            with self.subTest(path=path.name):
                if path.name == ".DS_Store":
                    continue
                if path.is_dir():
                    self.assertRegex(path.name, rf"^{PART_RE.pattern}$")
                else:
                    self.assertIn(path.name, allowed_files)

    def test_every_part_directory_carries_its_evidence_readme(self):
        directories = [
            path
            for path in ROMDIR.iterdir()
            if path.is_dir() and path.name.startswith("23710-")
        ]
        self.assertTrue(directories)
        for directory in directories:
            with self.subTest(directory=directory.name):
                readme = directory / "README.md"
                self.assertTrue(readme.is_file())
                self.assertGreater(len(readme.read_text(encoding="utf-8")), 0)

    def test_all_binaries_have_canonical_name_and_exact_md5_sidecar(self):
        binaries = list(ROMDIR.glob("23710-*/*.bin"))
        binaries.extend(ROMDIR.glob("23710-*/mods/*/*.bin"))
        self.assertTrue(binaries)
        for binary in binaries:
            with self.subTest(binary=binary.relative_to(ROMDIR)):
                self.assertRegex(binary.name, rf"^{BIN_RE.pattern}$")
                digest = hashlib.md5(binary.read_bytes()).hexdigest()
                sidecar = binary.with_name(binary.name + ".md5")
                self.assertEqual(
                    sidecar.read_text(encoding="ascii"),
                    f"{digest} *{binary.name}\n",
                )

    def test_each_mod_has_own_directory_and_readme(self):
        for mods in ROMDIR.glob("23710-*/mods"):
            with self.subTest(mods=mods.relative_to(ROMDIR)):
                self.assertFalse((mods / "README.md").exists())
                mod_dirs = [path for path in mods.iterdir() if path.is_dir()]
                self.assertTrue(mod_dirs)
                self.assertFalse(any(path.is_file() for path in mods.iterdir()))
                for mod in mod_dirs:
                    self.assertTrue((mod / "README.md").is_file())
                    self.assertEqual(len(list(mod.glob("*.bin"))), 1)

    def test_registry_covers_and_identifies_stock_sources(self):
        with (ROMDIR / "roms.csv").open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            self.assertEqual(
                reader.fieldnames, ["path", "rom", "stage", "sha256", "note"]
            )
            rows = list(reader)
        self.assertTrue(rows)
        for row in rows:
            with self.subTest(path=row["path"], field="note"):
                self.assertTrue(row["note"].strip())
                self.assertNotIn("\n", row["note"])
            with self.subTest(path=row["path"], field="stage"):
                if row["rom"]:
                    self.assertIn(row["stage"], rom_homology.STAGES)
                else:
                    self.assertEqual(row["stage"], "")
        registered_paths = [row["path"] for row in rows]
        self.assertEqual(
            registered_paths,
            sorted(registered_paths),
        )
        self.assertEqual(len(registered_paths), len(set(registered_paths)))
        for row in rows:
            path = Path(row["path"])
            with self.subTest(path=path):
                self.assertEqual(len(path.parts), 2)
                self.assertRegex(path.parts[0], rf"^{PART_RE.pattern}$")
                self.assertRegex(path.name, rf"^{BIN_RE.pattern}$")
                binary = ROMDIR / path
                self.assertTrue(binary.is_file())
                self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")
                self.assertEqual(
                    row["sha256"],
                    hashlib.sha256(binary.read_bytes()).hexdigest(),
                )
        stock_sources = {
            str(path.relative_to(ROMDIR))
            for path in ROMDIR.glob("23710-*/*.bin")
        }
        self.assertEqual(set(registered_paths), stock_sources)


class IdentityStringTest(unittest.TestCase):
    def test_unpopulated_block_reads_as_absent(self):
        image = build_image("JK08A", "1JK08A00000", first="7MFKAVN86")
        self.assertEqual(
            rom_homology.read_identity(image.data),
            ("1JK08A00000", ("7MFKAVN86", "")),
        )

    def test_space_padded_second_block_keeps_its_identifier(self):
        image = build_image(
            "JK00C", "1JK00C00000", first="7MFKAVN86", second="8MFKPCN14  "
        )
        self.assertEqual(
            rom_homology.read_identity(image.data)[1], ("7MFKAVN86", "8MFKPCN14")
        )

    def test_part_prefixed_header_carries_the_software_string(self):
        image = build_image("1EK7A", "11EK7A00000", first="2FZ35YN21")
        data = bytearray(image.data)
        data[0x006F00:0x006F09] = b"1UX0A\x01A\x06\x04"
        data[0x007000:0x007009] = b"1EK7A\x01A\x06\x04"
        data[0x007009:0x007014] = bytes(11)
        self.assertEqual(
            rom_homology.read_identity(data), ("11EK7A00000", ("2FZ35YN21", ""))
        )
        data[0x006F08] ^= 1
        self.assertEqual(rom_homology.read_identity(data)[1], ("", ""))

    def _families(self, members, software_ids):
        return {
            "family": {
                "kind": "exact-code",
                "members": list(members),
                "canonical": members[0],
                "mcu": "SH7058",
                "flash_size": 0x9000,
                "software_ids": list(software_ids),
                "same_address_inheritance": True,
                "evidence": "synthetic",
            }
        }

    def _layout_family(self, members, inherits, layouts):
        return {
            "members": list(members),
            "canonical": members[0],
            "same_address_inheritance": inherits,
            "layouts": layouts,
        }

    def test_inheriting_family_has_one_layout_of_its_canonical_rom(self):
        rom_homology.validate_layouts(
            self._layout_family(["JK08A", "JK00A"], True, {"7mfk": "JK08A"}),
            "family",
            set(),
        )
        for layouts in ({"7mfk": "JK00A"}, {"7mfk": "JK08A", "jk00a": "JK00A"}):
            with self.subTest(layouts=layouts):
                with self.assertRaises(rom_homology.HomologyError):
                    rom_homology.validate_layouts(
                        self._layout_family(["JK08A", "JK00A"], True, layouts),
                        "family",
                        set(),
                    )

    def test_family_without_inheritance_needs_a_layout_per_member(self):
        rom_homology.validate_layouts(
            self._layout_family(
                ["JK00C", "JK00D"], False, {"jk00c": "JK00C", "jk00d": "JK00D"}
            ),
            "family",
            set(),
        )
        with self.assertRaises(rom_homology.HomologyError) as raised:
            rom_homology.validate_layouts(
                self._layout_family(["JK00C", "JK00D"], False, {"jk00c": "JK00C"}),
                "family",
                set(),
            )
        self.assertIn("its own layout", str(raised.exception))

    def test_layout_ids_are_well_formed_and_unique_across_families(self):
        for layout in ("J", "JK00C", "jk_00c", "toolonglayout"):
            with self.subTest(layout=layout):
                with self.assertRaises(rom_homology.HomologyError):
                    rom_homology.validate_layouts(
                        self._layout_family(["JK78C"], False, {layout: "JK78C"}),
                        "family",
                        set(),
                    )
        with self.assertRaises(rom_homology.HomologyError) as raised:
            rom_homology.validate_layouts(
                self._layout_family(["JK78C"], False, {"jk78c": "JK78C"}),
                "family",
                {"jk78c"},
            )
        self.assertIn("declared twice", str(raised.exception))

    def test_empty_software_ids_are_rejected(self):
        images = {"JK08A": build_image("JK08A", "1JK08A00000", first="7MFKAVN86")}
        with self.assertRaises(rom_homology.HomologyError) as raised:
            rom_homology.validate_software_ids(images, self._families(["JK08A"], []))
        self.assertIn("at least one identifier", str(raised.exception))

    def test_identifier_absent_from_every_member_is_rejected(self):
        images = {"JK08A": build_image("JK08A", "1JK08A00000", first="7MFKAVN86")}
        with self.assertRaises(rom_homology.HomologyError) as raised:
            rom_homology.validate_software_ids(
                images, self._families(["JK08A"], ["8MFK36N15"])
            )
        self.assertIn("no member image carries", str(raised.exception))

    def test_member_without_a_declared_identifier_is_rejected(self):
        images = {
            "JK00C": build_image(
                "JK00C", "1JK00C00000", first="7MFKAVN86", second="8MFKPCN14"
            ),
            "JK00D": build_image(
                "JK00D", "1JK00D00000", first="7MFKAVN86", second="8MFK36N15"
            ),
        }
        with self.assertRaises(rom_homology.HomologyError) as raised:
            rom_homology.validate_software_ids(
                images, self._families(["JK00C", "JK00D"], ["8MFKPCN14"])
            )
        self.assertIn("carry no declared identifier", str(raised.exception))

    def test_declared_identifiers_of_a_split_family_are_accepted(self):
        images = {
            "JK00C": build_image(
                "JK00C", "1JK00C00000", first="7MFKAVN86", second="8MFKPCN14"
            ),
            "JK00D": build_image(
                "JK00D", "1JK00D00000", first="7MFKAVN86", second="8MFK36N15"
            ),
        }
        rom_homology.validate_software_ids(
            images, self._families(["JK00C", "JK00D"], ["8MFKPCN14", "8MFK36N15"])
        )


class ParkedAndAnchorHomologyTest(unittest.TestCase):
    def test_select_pairs_computes_anchor_pairs_plus_same_size_non_anchor_pairs(self):
        def fake_image(label, size, stage="active"):
            return rom_homology.Image(
                label=label,
                path=Path(f"{label}.bin"),
                registry_path=f"23710-{label}/1{label}-20260101-stock.bin",
                sha256="0" * 64,
                data=b"\xff" * size,
                stage=stage,
            )

        images = {
            "A58": fake_image("A58", 0x1000),
            "B58": fake_image("B58", 0x1000),
            "A59": fake_image("A59", 0x1800),
            "P58": fake_image("P58", 0x1000, stage="parked"),
            "Q58": fake_image("Q58", 0x1000, stage="parked"),
            "P59": fake_image("P59", 0x1800, stage="parked"),
        }
        pairs = rom_homology.select_pairs(images, anchors=("A58", "B58", "A59"))
        expected = sorted(
            [
                # O(K^2) anchor-to-anchor (including cross-size)
                ("A58", "A59"),
                ("A58", "B58"),
                ("A59", "B58"),
                # O(N*K) non-anchor vs same-size anchors only
                ("A58", "P58"),
                ("B58", "P58"),
                ("A58", "Q58"),
                ("B58", "Q58"),
                ("A59", "P59"),
            ]
        )
        self.assertEqual(pairs, expected)

    def test_validate_families_ignores_parked_and_rejects_parked_membership(self):
        active = build_image("JK08A", "1JK08A00000", first="7MFKAVN86")
        parked = rom_homology.Image(
            label="PK01A",
            path=Path("PK01A.bin"),
            registry_path="23710-PK01A/1PK01A-20260101-stock.bin",
            sha256="0" * 64,
            data=active.data,
            stage=rom_homology.STAGE_PARKED,
        )
        families = {
            "test": {
                "kind": "distinct-code",
                "members": ["JK08A"],
                "canonical": "JK08A",
                "mcu": "SH7058",
                "flash_size": len(active.data),
                "software_ids": ["7MFKAVN86"],
                "same_address_inheritance": False,
                "layouts": {"7mfk": "JK08A"},
                "evidence": "synthetic",
            }
        }
        rom_homology.validate_families({"JK08A": active, "PK01A": parked}, families)

        families["test"]["members"] = ["JK08A", "PK01A"]
        with self.assertRaises(rom_homology.HomologyError) as raised:
            rom_homology.validate_families({"JK08A": active, "PK01A": parked}, families)
        self.assertIn("parked ROMs cannot belong to a family", str(raised.exception))

    def test_validate_parked_checks_md5_identity_and_factory_checksums(self):
        import tempfile

        stock = (ROMDIR / "23710-JK08A" / "1JK08A-20260726-stock.bin").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rom_path = root / "1JK08A-20260726-stock.bin"
            rom_path.write_bytes(stock)
            md5 = hashlib.md5(stock).hexdigest()
            sidecar = rom_path.with_name(rom_path.name + ".md5")
            sidecar.write_text(f"{md5} *{rom_path.name}\n", encoding="ascii")

            parked = rom_homology.Image(
                label="JK08A",
                path=rom_path,
                registry_path="23710-JK08A/1JK08A-20260726-stock.bin",
                sha256=hashlib.sha256(stock).hexdigest(),
                data=stock,
                stage=rom_homology.STAGE_PARKED,
            )
            rom_homology.validate_parked({"JK08A": parked}, root / "roms.csv")

            # Wrong label vs calibration string fails
            wrong_label = rom_homology.Image(
                label="ZZ99Z",
                path=rom_path,
                registry_path="23710-ZZ99Z/1ZZ99Z-20260726-stock.bin",
                sha256=parked.sha256,
                data=stock,
                stage=rom_homology.STAGE_PARKED,
            )
            with self.assertRaises(rom_homology.HomologyError) as raised:
                rom_homology.validate_parked({"ZZ99Z": wrong_label}, root / "roms.csv")
            self.assertIn("calibration", str(raised.exception))

            # Corrupted checksum byte fails factory checksum audit
            corrupt = bytearray(stock)
            corrupt[0x8300] ^= 0x01
            corrupt_bytes = bytes(corrupt)
            rom_path.write_bytes(corrupt_bytes)
            sidecar.write_text(
                f"{hashlib.md5(corrupt_bytes).hexdigest()} *{rom_path.name}\n",
                encoding="ascii",
            )
            corrupt_img = rom_homology.Image(
                label="JK08A",
                path=rom_path,
                registry_path=parked.registry_path,
                sha256=hashlib.sha256(corrupt_bytes).hexdigest(),
                data=corrupt_bytes,
                stage=rom_homology.STAGE_PARKED,
            )
            with self.assertRaises(rom_homology.HomologyError) as raised:
                rom_homology.validate_parked({"JK08A": corrupt_img}, root / "roms.csv")
            self.assertIn("checksum audit failed", str(raised.exception))

            # Missing MD5 sidecar fails
            sidecar.unlink()
            with self.assertRaises(rom_homology.HomologyError) as raised:
                rom_homology.validate_parked({"JK08A": parked}, root / "roms.csv")
            self.assertIn("missing MD5 sidecar", str(raised.exception))

    def test_homology_anchor_decouples_anchor_labels_and_validates_type(self):
        families = {
            "default_l0": {
                "layouts": {"l0a": "A1"},
            },
            "l0_not_anchor": {
                "l0": True,
                "homology_anchor": False,
                "layouts": {"l0b": "B1"},
            },
            "non_l0_anchor": {
                "l0": False,
                "homology_anchor": True,
                "layouts": {"nl0c": "C1"},
            },
            "non_l0_default": {
                "l0": False,
                "layouts": {"nl0d": "D1"},
            },
        }
        self.assertEqual(rom_homology.anchor_labels(families), ("A1", "C1"))

        active = build_image("JK08A", "1JK08A00000", first="7MFKAVN86")
        valid_family = {
            "test": {
                "kind": "distinct-code",
                "members": ["JK08A"],
                "canonical": "JK08A",
                "mcu": "SH7058",
                "flash_size": len(active.data),
                "software_ids": ["7MFKAVN86"],
                "same_address_inheritance": False,
                "l0": True,
                "homology_anchor": False,
                "layouts": {"7mfk": "JK08A"},
                "evidence": "synthetic",
            }
        }
        rom_homology.validate_families({"JK08A": active}, valid_family)

        for bad in ("true", 1, None):
            with self.subTest(homology_anchor=bad):
                bad_family = {"test": {**valid_family["test"], "homology_anchor": bad}}
                with self.assertRaises(rom_homology.HomologyError) as raised:
                    rom_homology.validate_families({"JK08A": active}, bad_family)
                self.assertIn("homology_anchor must be a boolean", str(raised.exception))

    def test_select_pairs_collapses_exact_code_siblings_to_canonical_pair(self):
        def fake_image(label, size):
            return rom_homology.Image(
                label=label,
                path=Path(f"{label}.bin"),
                registry_path=f"23710-{label}/1{label}-20260101-stock.bin",
                sha256="0" * 64,
                data=b"\xff" * size,
            )

        images = {
            "A58": fake_image("A58", 0x1000),
            "A58_SIB": fake_image("A58_SIB", 0x1000),
            "B58": fake_image("B58", 0x1000),
            "C58": fake_image("C58", 0x1000),
            "C58_SIB": fake_image("C58_SIB", 0x1000),
            "D58": fake_image("D58", 0x1000),
            "D58_NEAR": fake_image("D58_NEAR", 0x1000),
        }
        families = {
            "fam_a": {
                "kind": "exact-code",
                "members": ["A58", "A58_SIB"],
                "canonical": "A58",
                "same_address_inheritance": True,
                "layouts": {"a58": "A58"},
            },
            "fam_b": {
                "kind": "distinct-code",
                "members": ["B58"],
                "canonical": "B58",
                "same_address_inheritance": False,
                "layouts": {"b58": "B58"},
            },
            "fam_c_non_anchor": {
                "kind": "exact-code",
                "members": ["C58", "C58_SIB"],
                "canonical": "C58",
                "same_address_inheritance": True,
                "l0": False,
                "layouts": {"c58": "C58"},
            },
            "fam_d_near": {
                "kind": "near-code",
                "members": ["D58", "D58_NEAR"],
                "canonical": "D58",
                "same_address_inheritance": False,
                "l0": False,
                "layouts": {"d58": "D58", "d58n": "D58_NEAR"},
            },
        }
        pairs = rom_homology.select_pairs(
            images, anchors=rom_homology.anchor_labels(families), families=families
        )
        expected = sorted(
            [
                # Anchor-to-anchor
                ("A58", "B58"),
                # Anchor exact-code sibling collapses to canonical only
                ("A58", "A58_SIB"),
                # Non-anchor exact-code canonical compares against anchors; sibling collapses to canonical
                ("A58", "C58"),
                ("B58", "C58"),
                ("C58", "C58_SIB"),
                # Non-inheriting near-code members compare against all same-size anchors
                ("A58", "D58"),
                ("B58", "D58"),
                ("A58", "D58_NEAR"),
                ("B58", "D58_NEAR"),
            ]
        )
        self.assertEqual(pairs, expected)


if __name__ == "__main__":
    unittest.main()
