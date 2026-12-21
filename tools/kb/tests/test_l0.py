import csv
import hashlib
import io
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path

from kb.repo import KbError

from kb import l0, repo

_IMG = bytearray(b"\x00\x09" * 0x100)
_IMG[0x100:0x104] = bytes.fromhex("910e430b")  # mov.w @(0x120),r1; jsr @r3
_IMG[0x120:0x122] = bytes.fromhex("826e")
IMAGE = bytes(_IMG)
IMAGE_SHA = hashlib.sha256(IMAGE).hexdigest()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def table(header, *rows):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


class SyntheticRoot:
    """A repository root with one layout, `t1`, of image `T1`."""

    def __init__(self, base):
        self.root = Path(base) / "repo"
        root = self.root
        (root / "rom-images/T1").mkdir(parents=True)
        (root / "rom-images/T1/T1.bin").write_bytes(IMAGE)
        write(
            root / repo.CATALOG,
            table(("path", "rom", "sha256", "note"), ("T1/T1.bin", "T1", IMAGE_SHA, "synthetic")),
        )
        write(
            root / repo.HOMOLOGY,
            (
                '[family.test]\nkind = "exact-code"\nmembers = ["T1"]\ncanonical = "T1"\n'
                'mcu = "SH7058"\nsame_address_inheritance = false\nlayouts = { t1 = "T1" }\n'
            ),
        )
        write(
            root / repo.CONFIG,
            (
                '[l0]\nscripts = ["ExportGraph.java"]\n\n'
                "[l0.census.t1]\n"
                'interp = "defs/registries/T1.interp.csv"\n'
                'copy_helpers = ["22558"]\n'
            ),
        )
        write(root / repo.GHIDRA_PIN, "#!/bin/sh\nGHIDRA_VERSION=12.1.2\n")
        write(root / repo.GHIDRA_SCRIPTS / "ExportGraph.java", "class ExportGraph {}\n")
        write(
            root / "defs/registries/T1.interp.csv",
            table(
                ("family", "kernel", "wrapper"),
                ("explicit", "00026944", "00026084"),
                ("explicit", "26984", "26984"),
            ),
        )

    def stage(self, base):
        stage = Path(base) / "stage"
        write(stage / "program.sha256", IMAGE_SHA + "\n")
        write(stage / "program.txt", "T1.bin\n")
        write(
            stage / "funcs.csv",
            table(
                ("addr", "name", "size", "is_thunk", "is_external"),
                ("00000104", "FUN_00000104", "4", "false", "false"),
                ("100", "main", "4", "false", "false"),
            ),
        )
        write(stage / "calls.csv", table(("src", "dst"), ("100", "104"), ("100", "104")))
        write(
            stage / "xrefs.csv",
            table(("func_addr", "periph_addr", "kind"), ("100", "FFFF8000", "R")),
        )
        write(
            stage / "function_signatures.csv",
            table(
                ("addr", "size", "instructions", "exact_sha256", "mnemonic_sha256", "shape_sha256"),
                ("100", "4", "2", "AB", "cd", "ef"),
            ),
        )
        write(
            stage / "function_ranges.csv",
            table(
                ("func_addr", "start", "len"),
                ("104", "104", "4"),
                ("100", "100", "4"),
            ),
        )
        write(
            stage / "function_references.csv",
            table(
                ("func_addr", "ins_addr", "ref_addr", "ref_type"),
                ("100", "100", "120", "read"),
                ("100", "102", "ffff1000", "read"),
            ),
        )
        census = (
            "kernel",
            "wrapper",
            "slot",
            "accessor",
            "callsite",
            "func",
            "bt_r4",
            "bt_r5",
            "bt_r6",
            "df_r4",
            "df_r5",
            "df_r6",
            "df_r7",
            "k4",
            "k5",
            "k6",
            "k7",
            "verdict",
            "branch",
        )
        for kernel in ("26944", "26984"):
            write(
                stage / f"accessors.{kernel}.csv",
                table(
                    census,
                    (
                        kernel,
                        "26084",
                        "",
                        "",
                        "102",
                        "orig",
                        "13d14",
                        "",
                        "",
                        "13d14",
                        "",
                        "",
                        "",
                        "pool",
                        "none",
                        "none",
                        "none",
                        "agree",
                        "",
                    ),
                ),
            )
        return stage


class NormalFormTest(unittest.TestCase):
    def test_rows_are_padded_sorted_unique_and_names_are_dropped(self):
        text = table(
            ("addr", "name", "size", "is_thunk", "is_external"),
            ("1A0", "FUN_1", "10", "false", "false"),
            ("000000FF", "main", "2", "true", "false"),
            ("1a0", "FUN_1", "10", "false", "false"),
        )
        normal, rows = l0.normalize("funcs.csv", text, "funcs.csv")
        self.assertEqual(rows, 2)
        self.assertEqual(
            normal,
            "addr,size,is_thunk,is_external\n000000ff,2,true,false\n000001a0,10,false,false\n",
        )

    def test_addresses_sort_by_value_and_empty_cells_first(self):
        columns = l0.columns_of("function_references.csv")
        rows = [
            ("00000100", "00000102", "00000120", "read"),
            ("00000100", "00000102", "00000120", ""),
            ("00000100", "00000100", "ffff1000", "read"),
        ]
        text, count = l0.render(columns, rows)
        lines = text.splitlines()[1:]
        self.assertEqual(count, 3)
        self.assertEqual(lines[0], "00000100,00000100,ffff1000,read")
        self.assertEqual(lines[1], "00000100,00000102,00000120,")

    def test_quoting_only_where_a_value_requires_it(self):
        text = table(
            ("func_addr", "ins_addr", "ref_addr", "ref_type"),
            ("100", "100", "ffff1000", "read,write"),
        )
        normal, _ = l0.normalize("function_references.csv", text, "function_references.csv")
        self.assertIn('"read,write"', normal)
        self.assertIn("00000100,00000100,ffff1000,", normal)

    def test_changed_columns_and_bad_cells_are_refused(self):
        with self.assertRaisesRegex(KbError, "columns differ"):
            l0.normalize("calls.csv", "src,dst,extra\n1,2,3\n", "calls.csv")
        with self.assertRaisesRegex(KbError, "not an address"):
            l0.normalize("calls.csv", "src,dst\n1,zz\n", "calls.csv")
        with self.assertRaisesRegex(KbError, "not a boolean"):
            l0.normalize(
                "funcs.csv", "addr,size,is_thunk,is_external\n1,2,yes,false\n", "funcs.csv"
            )
        with self.assertRaisesRegex(KbError, "empty cell"):
            l0.normalize("calls.csv", "src,dst\n1,\n", "calls.csv")


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.synthetic = SyntheticRoot(self.scratch.name)
        self.root = self.synthetic.root
        self.layout = repo.layout("t1", self.root)
        self.plan = l0.census("t1", self.root)
        self.stage = self.synthetic.stage(self.scratch.name)
        self.target = self.root / repo.L0 / "t1"
        l0.build(self.layout, self.plan, self.stage, self.target, self.root)

    def failures(self):
        return [f"{failure.path}: {failure.key}" for failure in l0.check_all(self.root)]

    def test_census_plan_reads_the_registry(self):
        self.assertEqual(self.plan.kernels, ("00026944", "00026984"))
        self.assertEqual(self.plan.fused, ("00026984",))
        self.assertEqual(self.plan.copy_helpers, ("00022558",))
        self.assertIn("accessors.26944.csv", l0.expected_files(self.plan))

    def test_a_built_layout_passes_and_its_manifest_parses(self):
        self.assertEqual(self.failures(), [])
        manifest = tomllib.loads((self.target / l0.MANIFEST).read_text())
        self.assertEqual(manifest["image_sha256"], IMAGE_SHA)
        self.assertEqual(manifest["program"], "T1.bin")
        self.assertEqual(manifest["ghidra"], "12.1.2")
        self.assertEqual(manifest["census"]["fused"], ["00026984"])
        self.assertEqual(manifest["files"]["calls.csv"]["rows"], 1)
        rendered = l0.render_manifest(manifest)
        self.assertEqual(rendered, (self.target / l0.MANIFEST).read_text())

    def test_a_rebuild_is_byte_identical(self):
        again = Path(self.scratch.name) / "again"
        l0.build(self.layout, self.plan, self.stage, again, self.root)
        self.assertEqual(l0.compare_dirs(again, self.target), [])
        (again / "calls.csv").write_text("src,dst\n")
        self.assertEqual(l0.compare_dirs(again, self.target), ["calls.csv"])

    def test_a_partial_export_is_refused(self):
        (self.stage / "accessors.26984.csv").unlink()
        with self.assertRaisesRegex(KbError, "partial export"):
            l0.build(self.layout, self.plan, self.stage, Path(self.scratch.name) / "x", self.root)

    def test_a_program_of_another_image_is_refused(self):
        write(self.stage / "program.sha256", "0" * 64 + "\n")
        with self.assertRaisesRegex(KbError, "registered T1 image"):
            l0.build(self.layout, self.plan, self.stage, Path(self.scratch.name) / "x", self.root)

    def test_an_edited_file_fails_its_digest(self):
        with (self.target / "calls.csv").open("a") as out:
            out.write("00000104,00000100\n")
        self.assertEqual(self.failures(), ["l0/t1/calls.csv: sha256"])

    def test_a_file_out_of_normal_form_fails_even_with_a_matching_manifest(self):
        path = self.target / "calls.csv"
        path.write_text("src,dst\n104,100\n")
        manifest = (self.target / l0.MANIFEST).read_text()
        entry = tomllib.loads(manifest)["files"]["calls.csv"]["sha256"]
        (self.target / l0.MANIFEST).write_text(manifest.replace(entry, repo.sha256_file(path)))
        self.assertEqual(self.failures(), ["l0/t1/calls.csv: normal-form"])

    def test_pins_catalog_scripts_and_census_are_compared(self):
        write(self.root / repo.GHIDRA_PIN, "GHIDRA_VERSION=12.2\n")
        write(self.root / repo.GHIDRA_SCRIPTS / "ExportGraph.java", "changed\n")
        with (self.root / "defs/registries/T1.interp.csv").open("a") as out:
            out.write("explicit,00026a60,00026aa0\n")
        self.assertEqual(
            self.failures(),
            [
                "l0/t1/manifest.toml: ghidra",
                "l0/t1/manifest.toml: scripts.ExportGraph.java",
                "l0/t1/manifest.toml: census",
                "l0/t1/manifest.toml: files.accessors.26a60.csv",
            ],
        )

    def test_catalog_digest_change_fails(self):
        catalog = (self.root / repo.CATALOG).read_text()
        write(self.root / repo.CATALOG, catalog.replace(IMAGE_SHA, "1" * 64))
        self.assertEqual(self.failures(), ["l0/t1/manifest.toml: image_sha256"])

    def test_unlisted_missing_and_stray_entries_fail(self):
        write(self.target / "extra.csv", "a\n")
        (self.target / "xrefs.csv").unlink()
        (self.root / repo.L0 / "zz").mkdir()
        self.assertEqual(
            self.failures(),
            [
                "l0/t1/extra.csv: file",
                "l0/t1/xrefs.csv: file",
                "l0/zz: layout",
            ],
        )

    def test_a_layout_without_export_fails(self):
        shutil.rmtree(self.target)
        self.assertEqual(self.failures(), ["l0/t1/manifest.toml: layout"])

    def test_the_normal_form_cache_skips_verified_files_and_prunes_stale_keys(self):
        cache = self.root / repo.STATE / "cache" / "l0-normal.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('["stale-v1-digest"]\n', encoding="utf-8")
        self.assertEqual(self.failures(), [])
        self.assertTrue(cache.is_file())
        cached = cache.read_text(encoding="utf-8")
        self.assertIn(repo.sha256_file(self.target / "calls.csv"), cached)
        self.assertNotIn("stale-v1-digest", cached)

    def test_build_compacts_trivial_pool_reads_and_check_rejects_unelided_refs(self):
        # 0x100 mov.w @(0x120),r1 pool read was elided during build; RAM read stays.
        refs_path = self.target / "function_references.csv"
        self.assertEqual(
            refs_path.read_text(encoding="utf-8"),
            "func_addr,ins_addr,ref_addr,ref_type\n00000100,00000102,ffff1000,read\n",
        )
        # Re-injecting the trivial pool read and updating manifest still fails compact check.
        unelided = (
            "func_addr,ins_addr,ref_addr,ref_type\n"
            "00000100,00000100,00000120,read\n"
            "00000100,00000102,ffff1000,read\n"
        )
        refs_path.write_text(unelided, encoding="utf-8")
        manifest = tomllib.loads((self.target / l0.MANIFEST).read_text(encoding="utf-8"))
        manifest["files"]["function_references.csv"] = {
            "sha256": repo.sha256_file(refs_path),
            "rows": 2,
        }
        (self.target / l0.MANIFEST).write_text(l0.render_manifest(manifest), encoding="utf-8")
        self.assertEqual(self.failures(), ["l0/t1/function_references.csv: compact"])

    def test_check_rejects_invalid_function_ranges(self):
        self.registry("00000100,00000102,in the body")
        ranges_path = self.target / "function_ranges.csv"
        ranges_path.write_text("func_addr,start,len\n00000100,00000100,3\n", encoding="utf-8")
        manifest = tomllib.loads((self.target / l0.MANIFEST).read_text(encoding="utf-8"))
        manifest["files"]["function_ranges.csv"] = {
            "sha256": repo.sha256_file(ranges_path),
            "rows": 1,
        }
        (self.target / l0.MANIFEST).write_text(l0.render_manifest(manifest), encoding="utf-8")
        self.assertEqual(self.failures(), ["l0/t1/function_ranges.csv: ranges"])

    def test_build_rejects_reference_outside_function_body(self):
        with (self.stage / "function_references.csv").open("a", encoding="utf-8") as out:
            out.write("00000100,00000108,ffff1000,read\n")
        with self.assertRaisesRegex(KbError, "outside body of function 00000100"):
            l0.build(self.layout, self.plan, self.stage, Path(self.scratch.name) / "bad", self.root)

    def registry(self, *rows):
        write(
            self.root / l0.MERGES / "t1.csv",
            "# Fragments of layout t1.\nentry,fragment,note\n"
            + "".join(f"{row}\n" for row in rows),
        )

    def test_the_joins_of_the_merge_registry_are_required(self):
        self.registry(
            "00000100,00000102,in the body",
            "00000100,00000104,a function entry",
            "00000106,00000108,no function",
            "00000100,0000010a,outside the body",
        )
        self.assertEqual(l0.merges("t1", self.root)[0], (0x100, 0x102))
        self.assertEqual(
            self.failures(),
            [
                "tools/ghidra/merges/t1.csv: 00000104",
                "tools/ghidra/merges/t1.csv: 00000106",
                "tools/ghidra/merges/t1.csv: 0000010a",
            ],
        )

    def test_a_malformed_or_foreign_merge_registry_fails(self):
        self.registry("100,102,short addresses")
        write(self.root / l0.MERGES / "zz.csv", "entry,fragment,note\n")
        self.assertEqual(
            self.failures(),
            [
                "tools/ghidra/merges/t1.csv: syntax",
                "tools/ghidra/merges/zz.csv: layout",
            ],
        )
        self.registry("00000100,00000102,a", "00000104,00000102,b")
        with self.assertRaisesRegex(KbError, "a fragment joins one other function"):
            l0.merges("t1", self.root)


class ReviewTest(unittest.TestCase):
    def export(self, base, functions):
        """An L0 directory of `functions`, {entry: body addresses}."""
        write(
            base / "funcs.csv",
            table(
                ("addr", "size", "is_thunk", "is_external"),
                *(
                    (f"{entry:08x}", 2 * len(body), "false", "false")
                    for entry, body in functions.items()
                ),
            ),
        )
        range_rows = []
        for entry, body in sorted(functions.items()):
            addrs = sorted(body)
            start = end = None
            for address in addrs:
                if start is None:
                    start, end = address, address + 2
                elif end is not None and address == end:
                    end += 2
                else:
                    assert end is not None
                    range_rows.append((f"{entry:08x}", f"{start:08x}", end - start))
                    start, end = address, address + 2
            if start is not None and end is not None:
                range_rows.append((f"{entry:08x}", f"{start:08x}", end - start))
        write(base / "function_ranges.csv", table(("func_addr", "start", "len"), *range_rows))
        return base

    def test_joined_split_and_unchanged_functions_of_symbols(self):
        with tempfile.TemporaryDirectory() as scratch:
            old = self.export(
                Path(scratch) / "old",
                {
                    0x100: (0x100, 0x102),
                    0x104: (0x104, 0x106),
                    0x120: (0x120, 0x122),
                    0x130: (0x130,),
                },
            )
            new = self.export(
                Path(scratch) / "new",
                {
                    0x100: (0x100, 0x102, 0x104, 0x106),
                    0x120: (0x120,),
                    0x122: (0x122,),
                    0x130: (0x130,),
                },
            )
            names = {
                0x100: "joined",
                0x104: "fragment",
                0x120: "split",
                0x130: "same",
                0x200: "elsewhere",
            }
            self.assertEqual(
                l0.body_changes(old, new, names, image_data=IMAGE),
                [
                    "00000100 joined: size 4 -> 8",
                    "00000104 fragment: no function entry; the instruction lies in 00000100",
                    "00000120 split: size 4 -> 2; new entries in the former body: 00000122",
                ],
            )


if __name__ == "__main__":
    unittest.main()
