import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from patches.core import publish

ROOT = Path(__file__).resolve().parents[3]
STOCK = ROOT / "rom-images" / "23710-JK08A" / "1JK08A-20260726-stock.bin"


class ArtifactPublicationTest(unittest.TestCase):
    image = b"complete ROM bytes"

    def test_output_and_md5_sidecar_are_idempotent_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "image-complete.bin"
            self.assertTrue(publish.write_output(output, self.image))
            self.assertFalse(publish.write_output(output, self.image))
            self.assertTrue(publish.write_md5_sidecar(output, self.image))
            self.assertFalse(publish.write_md5_sidecar(output, self.image))
            output.write_bytes(b"different")
            with self.assertRaisesRegex(publish.PatchError, "existing output differs"):
                publish.write_output(output, self.image)

    def test_default_output_path_is_adjacent_and_non_destructive(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "example.bin"
            self.assertEqual(
                publish.default_output_path(source),
                Path(directory) / "example-complete.bin",
            )
            self.assertEqual(
                publish.default_output_path(source, suffix="map-switching"),
                Path(directory) / "example-map-switching.bin",
            )

    def test_md5_is_complete_before_the_rom_is_published(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "image.bin"
            sidecar = Path(f"{output}.md5")
            link = os.link

            def link_checked(source, destination):
                self.assertFalse(output.exists())
                if destination == output:
                    self.assertEqual(
                        sidecar.read_text(encoding="ascii"),
                        f"{publish.md5(self.image)} *image.bin\n",
                    )
                    self.assertEqual(source.read_bytes(), self.image)
                link(source, destination)

            with mock.patch.object(publish.os, "link", side_effect=link_checked):
                self.assertTrue(publish.write_output_with_md5(output, self.image))
            self.assertEqual(output.read_bytes(), self.image)
            self.assertFalse(publish.write_output_with_md5(output, self.image))

    def test_staging_failure_or_truncation_publishes_nothing_and_allows_retry(self):
        for truncate in (False, True):
            with self.subTest(truncate=truncate), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "image.bin"
                fsync = os.fsync
                calls = 0

                def sync(fd, truncate=truncate, fsync=fsync):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        if not truncate:
                            raise OSError("injected staging failure")
                        os.ftruncate(fd, 1)
                    fsync(fd)

                with (
                    mock.patch.object(publish.os, "fsync", side_effect=sync),
                    self.assertRaises((OSError, publish.PatchError)),
                ):
                    publish.write_output_with_md5(output, self.image)
                self.assertEqual(list(Path(directory).iterdir()), [])
                self.assertTrue(publish.write_output_with_md5(output, self.image))

    def test_publication_failure_preserves_existing_sidecar_and_allows_retry(self):
        for existing in (False, True):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "image.bin"
                sidecar = Path(f"{output}.md5")
                if existing:
                    publish.write_md5_sidecar(output, self.image)
                link = os.link

                def link_fail(source, destination, output=output, link=link):
                    if destination == output:
                        raise OSError("injected publication failure")
                    link(source, destination)

                with (
                    mock.patch.object(publish.os, "link", side_effect=link_fail),
                    self.assertRaisesRegex(OSError, "publication failure"),
                ):
                    publish.write_output_with_md5(output, self.image)
                self.assertEqual(list(Path(directory).iterdir()), [sidecar] if existing else [])
                self.assertTrue(publish.write_output_with_md5(output, self.image))

    def test_foreign_sidecar_prevents_rom_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "image.bin"
            sidecar = Path(f"{output}.md5")
            sidecar.write_bytes(b"foreign sidecar")
            with self.assertRaisesRegex(publish.PatchError, "artifact differs"):
                publish.write_output_with_md5(output, self.image)
            self.assertEqual(list(Path(directory).iterdir()), [sidecar])
            self.assertEqual(sidecar.read_bytes(), b"foreign sidecar")

    def test_concurrent_foreign_rom_is_not_overwritten_or_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "image.bin"
            link = os.link

            def link_race(source, destination):
                if destination == output:
                    output.write_bytes(b"foreign ROM")
                link(source, destination)

            with (
                mock.patch.object(publish.os, "link", side_effect=link_race),
                self.assertRaisesRegex(publish.PatchError, "artifact differs"),
            ):
                publish.write_output_with_md5(output, self.image)
            self.assertEqual(list(Path(directory).iterdir()), [output])
            self.assertEqual(output.read_bytes(), b"foreign ROM")

    def test_cleanup_preserves_replaced_or_modified_sidecar(self):
        for replace in (False, True):
            with self.subTest(replace=replace), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "image.bin"
                sidecar = Path(f"{output}.md5")
                link = os.link

                def link_modified(
                    source, destination, output=output, sidecar=sidecar, replace=replace, link=link
                ):
                    if destination == output:
                        content = sidecar.read_bytes() if replace else b"foreign data"
                        if replace:
                            sidecar.unlink()
                        sidecar.write_bytes(content)
                        raise OSError("injected publication failure")
                    link(source, destination)

                with (
                    mock.patch.object(publish.os, "link", side_effect=link_modified),
                    self.assertRaises(OSError),
                ):
                    publish.write_output_with_md5(output, self.image)
                self.assertEqual(list(Path(directory).iterdir()), [sidecar])
                if not replace:
                    self.assertEqual(sidecar.read_bytes(), b"foreign data")

    def test_default_outputs_reject_stock_collection_and_symlink_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            alias = Path(directory) / "stock"
            alias.symlink_to(STOCK.parent, target_is_directory=True)
            for source in (STOCK, alias / STOCK.name):
                with (
                    self.subTest(source=source),
                    self.assertRaisesRegex(publish.PatchError, "explicit --output"),
                ):
                    publish.default_output_path(source)


if __name__ == "__main__":
    unittest.main()
