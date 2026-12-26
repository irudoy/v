import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from kb.adapters import architecture, ledgers

from kb import compile as kb_compile
from kb import fingerprint, repo


def test_concurrent_hash_writes_use_distinct_temporary_files(tmp_path, monkeypatch):
    writers = [fingerprint.Hashes(tmp_path), fingerprint.Hashes(tmp_path)]
    for number, writer in enumerate(writers):
        name = f"{number}.txt"
        (tmp_path / name).write_text(name)
        writer.of(name)

    ready = Barrier(2, timeout=5)
    paths, replace = [], Path.replace

    def replace_together(temporary, destination):
        paths.append(temporary)
        ready.wait()
        return replace(temporary, destination)

    monkeypatch.setattr(Path, "replace", replace_together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for result in [pool.submit(writer.save) for writer in writers]:
            result.result()

    assert len(set(paths)) == 2
    assert all(path.parent == writers[0].path.parent and path.suffix == ".tmp" for path in paths)
    assert all(not path.exists() for path in paths)
    assert fingerprint.Hashes(tmp_path).entries in [writer.entries for writer in writers]


class BlobTest(unittest.TestCase):
    def test_blob_hashes_equal_git_hash_object(self):
        for path in ("tools/kb/config.toml", "l0/7mfk/manifest.toml"):
            expected = subprocess.run(
                ["git", "hash-object", path],
                cwd=repo.ROOT,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(fingerprint.blob((repo.ROOT / path).read_bytes()), expected)

    def test_the_inputs_cover_the_model_the_l0_and_the_images(self):
        paths = fingerprint.inputs()
        self.assertIn("kb/names.csv", paths)
        self.assertIn("tools/kb/src/kb/graph.py", paths)
        self.assertIn("l0/jk78c/function_ranges.csv", paths)
        self.assertIn("rom-images/23710-JK08A/1JK08A-20260726-stock.bin", paths)
        self.assertEqual(paths, sorted(set(paths)))

    def test_converted_ledgers_and_curated_names_are_outputs_not_compiler_inputs(self):
        paths = set(kb_compile.inputs())
        self.assertFalse(paths & {path.as_posix() for path in ledgers.PATHS.values()})
        self.assertNotIn("tools/ghidra/symbols/7mfk.csv", paths)
        self.assertNotIn("tools/ghidra/symbols/1nd.csv", paths)
        self.assertIn("tools/kb/owners.toml", paths)

    def test_architecture_entities_own_the_view_and_compiler_layers_bind_native_builders(self):
        paths = set(kb_compile.inputs())
        self.assertNotIn(architecture.ARCHITECTURE.as_posix(), paths)
        self.assertNotIn("tools/kb/src/kb/ledger_projection.py", paths)
        self.assertNotIn("tools/kb/src/kb/api.py", paths)
        self.assertIn("tools/kb/src/kb/census_graph.py", paths)
        self.assertIn("tools/kb/src/kb/_graph_external.py", paths)
        self.assertNotIn("tools/kb/src/kb/adapters/interp.py", paths)
        self.assertNotIn("tools/kb/src/kb/suggest.py", paths)
        self.assertIn("kb/chain/engine_speed.toml", paths)
        self.assertIn("tools/kb/src/kb/l0graph.py", paths)


class CacheTest(unittest.TestCase):
    def test_a_hash_is_recomputed_only_for_a_changed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("one\n")
            hashes = fingerprint.Hashes(root)
            first = hashes.of("a.txt")
            hashes.save()
            reread = fingerprint.Hashes(root)
            self.assertEqual(reread.entries["a.txt"][2], first)
            self.assertEqual(reread.of("a.txt"), first)
            self.assertFalse(reread.changed)
            (root / "a.txt").write_text("two, longer\n")
            self.assertNotEqual(reread.of("a.txt"), first)
            self.assertEqual(reread.of("missing.txt"), fingerprint.ABSENT)

    def test_equal_size_and_restored_mtime_do_not_hide_a_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "a.txt"
            source.write_text("one\n")
            stat = source.stat()
            hashes = fingerprint.Hashes(root)
            first = hashes.of("a.txt")
            hashes.save()
            source.write_text("two\n")
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertNotEqual(fingerprint.Hashes(root).of("a.txt"), first)


class FingerprintTest(unittest.TestCase):
    def test_the_digest_follows_every_pair_and_the_versions(self):
        base = fingerprint.digest([("a", "1"), ("b", "2")])
        self.assertEqual(base, fingerprint.digest([("b", "2"), ("a", "1")]))
        self.assertNotEqual(base, fingerprint.digest([("a", "1"), ("b", "3")]))
        self.assertNotEqual(base, fingerprint.digest([("a", "1")]))

    def test_dirty_lists_inputs_that_differ_from_head(self):
        found = fingerprint.Fingerprint("x", {"a": "1", "b": "2", "c": fingerprint.ABSENT})
        self.assertEqual(fingerprint.dirty(found, {"a": "1", "b": "9"}), ["b"])
        self.assertEqual(found.part(lambda path: path == "a"), fingerprint.digest([("a", "1")]))


class CompilerBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.fixture_inputs = (
            "kb/ram/fixture.toml",
            "kb/names.csv",
            "defs/registries/vq37-native-tables.toml",
            "tools/kb/config.toml",
            "rom-images/homology.toml",
            "rom-images/roms.csv",
            "l0/fixture/funcs.csv",
            "rom-images/fixture.bin",
        )
        self.active_modules = (
            "compile.py",
            "store.py",
            "graph.py",
            "census_graph.py",
            "_graph_external.py",
            "derive.py",
            "l0graph.py",
            "adapters/files.py",
        )
        self.read_only_modules = (
            "ledger_projection.py",
            "api.py",
        )
        for path in self.fixture_inputs:
            self.write(path, b"fixture input\n")
        for name in self.active_modules + self.read_only_modules:
            self.write(f"{kb_compile.PACKAGE}/{name}", b"VALUE = 1\n")
        from unittest.mock import patch

        self.enterContext(
            patch.object(
                kb_compile.adapters,
                "inputs",
                return_value=["kb/ram/fixture.toml", "defs/registries/vq37-native-tables.toml"],
            )
        )
        self.enterContext(patch.object(kb_compile.names, "inputs", return_value=["kb/names.csv"]))
        self.enterContext(patch.object(repo, "layouts", return_value={"fixture": None}))
        self.enterContext(
            patch.object(
                repo,
                "images",
                return_value={
                    "fixture": repo.Image(
                        "fixture", self.root / "rom-images/fixture.bin", "unused"
                    ),
                },
            )
        )

    def write(self, path, data):
        destination = self.root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)

    def test_read_only_and_projection_modules_do_not_change_compiler_fingerprint(self):
        before = fingerprint.compute(self.root)
        for name in self.read_only_modules:
            path = f"{kb_compile.PACKAGE}/{name}"
            self.write(path, b"VALUE = 200\n")
        after = fingerprint.compute(self.root)
        self.assertEqual(after.blobs, before.blobs)
        self.assertEqual(after.value, before.value)

    def test_each_active_module_content_changes_compiler_fingerprint(self):
        for name in self.active_modules:
            with self.subTest(module=name):
                before = fingerprint.compute(self.root)
                path = f"{kb_compile.PACKAGE}/{name}"
                self.write(path, b"VALUE = 200\n")
                after = fingerprint.compute(self.root)
                self.assertNotEqual(after.blobs[path], before.blobs[path])
                self.assertNotEqual(after.value, before.value)

    def test_fact_configuration_l0_and_image_content_remain_inputs(self):
        for path in self.fixture_inputs:
            with self.subTest(path=path):
                before = fingerprint.compute(self.root)
                self.write(path, b"changed fixture input with distinct length\n")
                after = fingerprint.compute(self.root)
                self.assertNotEqual(after.blobs[path], before.blobs[path])
                self.assertNotEqual(after.value, before.value)

    def test_an_unknown_nested_python_module_is_included(self):
        before = fingerprint.compute(self.root)
        path = f"{kb_compile.PACKAGE}/extensions/fixture.py"
        self.write(path, b"VALUE = 1\n")
        after = fingerprint.compute(self.root)
        self.assertEqual(after.blobs[path], fingerprint.blob(b"VALUE = 1\n"))
        self.assertEqual(set(after.blobs) - set(before.blobs), {path})
        self.assertNotEqual(after.value, before.value)

    def test_removing_an_active_module_changes_the_fingerprint(self):
        before = fingerprint.compute(self.root)
        path = f"{kb_compile.PACKAGE}/store.py"
        (self.root / path).unlink()
        after = fingerprint.compute(self.root)
        self.assertIn(path, before.blobs)
        self.assertNotIn(path, after.blobs)
        self.assertNotEqual(after.value, before.value)

    def test_removing_a_read_only_module_keeps_the_fingerprint(self):
        before = fingerprint.compute(self.root)
        (self.root / kb_compile.PACKAGE / "api.py").unlink()
        after = fingerprint.compute(self.root)
        self.assertEqual(after.blobs, before.blobs)
        self.assertEqual(after.value, before.value)


class ParkedCatalogFingerprintTest(unittest.TestCase):
    def test_adding_a_parked_rom_does_not_change_kb_fingerprint_or_inputs(self):
        from unittest.mock import patch

        active_csv = (
            "path,rom,stage,sha256,note\n"
            "fixture.bin,fixture,active," + "a" * 64 + ",active fixture\n"
        ).encode()
        fixture_inputs = (
            "kb/ram/fixture.toml",
            "kb/names.csv",
            "defs/registries/vq37-native-tables.toml",
            "tools/kb/config.toml",
            "rom-images/homology.toml",
            "l0/fixture/funcs.csv",
            "rom-images/fixture.bin",
        )
        active_modules = (
            "compile.py",
            "store.py",
            "graph.py",
            "derive.py",
            "l0graph.py",
            "adapters/files.py",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in fixture_inputs:
                dest = root / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"fixture input\n")
            for name in active_modules:
                dest = root / f"{kb_compile.PACKAGE}/{name}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"VALUE = 1\n")
            (root / "rom-images/roms.csv").write_bytes(active_csv)
            (root / "rom-images/parked.bin").write_bytes(b"parked bytes\n")
            with (
                patch.object(kb_compile.adapters, "inputs", return_value=["kb/ram/fixture.toml"]),
                patch.object(kb_compile.names, "inputs", return_value=["kb/names.csv"]),
                patch.object(repo, "layouts", return_value={"fixture": None}),
            ):
                before = fingerprint.compute(root)
                self.assertNotIn("rom-images/parked.bin", before.blobs)
                parked_csv = (
                    active_csv
                    + ("parked.bin,PK01A,parked," + "b" * 64 + ",parked fixture\n").encode()
                )
                (root / "rom-images/roms.csv").write_bytes(parked_csv)
                after = fingerprint.compute(root)
                self.assertEqual(after.blobs, before.blobs)
                self.assertEqual(after.value, before.value)
                self.assertNotIn("PK01A", repo.images(root))
                self.assertIn("PK01A", repo.images(root, include_parked=True))
                eeprom_csv = (
                    parked_csv + ("eeprom.bin,,," + "c" * 64 + ",external SPI EEPROM\n").encode()
                )
                (root / "rom-images/roms.csv").write_bytes(eeprom_csv)
                self.assertEqual(fingerprint.compute(root).value, before.value)
                self.assertNotIn("", repo.images(root))
                self.assertNotIn("", repo.images(root, include_parked=True))


if __name__ == "__main__":
    unittest.main()
