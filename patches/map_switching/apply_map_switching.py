"""Add the validated five-slot runtime to a compatible 7MFKAVN86 ROM.

The input may contain calibration and configuration changes below 0x20000. Its
identity, checksum state, patch anchors, erased allocation, vector prefix, and
complete upper ROM partition must match the selected stock baseline. Existing
input bytes are preserved outside the declared map-switching and checksum write
sets.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom as romkit  # noqa: E402
from romcore import rom_checksums  # noqa: E402

from patches import byte_diff  # noqa: E402
from patches import jk08a_checksums as canonical_checksums  # noqa: E402
from patches.map_switching import map_switching_compose as composer  # noqa: E402
from patches.map_switching import map_switching_layout as layout_model  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

DEFAULT_PAYLOADS = Path(__file__).with_name("map-switching-payloads.toml")


class PatchError(ValueError):
    """Raised when input, payload, output, or preservation checks fail."""


@dataclass(frozen=True)
class PatchResult:
    data: bytes
    source_sha256: str
    output_sha256: str
    source_checksums: rom_checksums.ChecksumValues
    output_checksums: rom_checksums.ChecksumValues
    composition_changed_bytes: int
    final_changed_bytes: int
    permitted_write_bytes: int
    checksum_changed_bytes: int


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def md5(data: bytes | bytearray | memoryview) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def default_output_path(source: str | Path, suffix: str = "map-switching") -> Path:
    source = Path(source)
    if source.resolve().is_relative_to((ROOT / "rom-images").resolve()):
        raise PatchError(
            "input is under rom-images; select an explicit --output outside the stock collection"
        )
    return source.with_name(f"{source.stem}-{suffix}.bin")


def load_payloads(
    layout: layout_model.Layout | None = None,
    path: str | Path = DEFAULT_PAYLOADS,
) -> dict[str, bytes]:
    """Read and SHA-validate the tracked raw machine-code payloads."""
    layout = layout or layout_model.load_layout()
    path = Path(path)
    with path.open("rb") as source:
        raw = tomllib.load(source)
    if raw.get("schema_version") != 1:
        raise PatchError(f"{path}: unsupported payload schema {raw.get('schema_version')!r}")
    units = raw.get("units")
    if not isinstance(units, dict):
        raise PatchError(f"{path}: missing [units] table")
    expected = set(layout.assembly_unit_by_key)
    actual = set(units)
    if actual != expected:
        raise PatchError(
            f"{path}: payload set differs; "
            f"missing={sorted(expected - actual)}; "
            f"extra={sorted(actual - expected)}"
        )
    result: dict[str, bytes] = {}
    for unit in layout.assembly_units:
        text = units[unit.key]
        if not isinstance(text, str):
            raise PatchError(f"{path}: {unit.key} payload is not text")
        try:
            blob = bytes.fromhex("".join(text.split()))
        except ValueError as error:
            raise PatchError(f"{path}: {unit.key} payload is not hexadecimal") from error
        try:
            result[unit.key] = layout_model.validate_assembled_blob(unit, blob)
        except ValueError as error:
            raise PatchError(f"{path}: {error}") from error
    return result


def load_blob_overrides(
    layout: layout_model.Layout,
    arguments: Iterable[tuple[str, str | Path]],
) -> dict[str, bytes]:
    overrides: dict[str, bytes] = {}
    for key, path in arguments:
        if key in overrides:
            raise PatchError(f"duplicate blob override for {key!r}")
        unit = layout.assembly_unit_by_key.get(key)
        if unit is None:
            raise PatchError(f"unknown assembly unit {key!r}")
        try:
            overrides[key] = layout_model.validate_assembled_blob(unit, path)
        except (OSError, ValueError) as error:
            raise PatchError(f"{path}: {error}") from error
    return overrides


def _final_write_offsets(
    layout: layout_model.Layout,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
) -> set[int]:
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    composition_offsets = set(
        chain.from_iterable(
            range(region.start, region.end) for region in composer.composition_write_ranges(layout)
        )
    )
    return composition_offsets | set(rom_checksums.checksum_byte_offsets(checksum_layout))


def _validate_slot_initialization(
    layout: layout_model.Layout,
    source: bytes,
    patched: bytes,
) -> None:
    for family in layout.families:
        canonical = source[family.canonical_address : family.canonical_address + family.byte_length]
        for address in family.copies:
            if patched[address : address + family.byte_length] != canonical:
                raise PatchError(
                    f"{family.key}: initialized map copy at {address:#x} differs from input Map 1"
                )


def _validate_preservation(
    layout: layout_model.Layout,
    source: bytes,
    patched: bytes,
    checksum_layout: rom_checksums.ChecksumLayout,
) -> tuple[int, int]:
    permitted = _final_write_offsets(layout, checksum_layout)
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(f"final image changes undeclared input byte at {min(outside):#x}")
    return len(changed), len(permitted)


def patch_image(  # noqa: PLR0913, PLR0917
    source: bytes | bytearray | memoryview,
    layout: layout_model.Layout | None = None,
    blobs: Mapping[str, bytes | bytearray | memoryview | str | Path] | None = None,
    source_name: str = "<memory>",
    stock_image: romkit.Image | None = None,
    checksum_layout: rom_checksums.ChecksumLayout | None = None,
    cruise_free_config: bytes | bytearray | memoryview | None = None,
    eeprom_config: bytes | bytearray | memoryview | None = None,
) -> PatchResult:
    """Return a checked, self-consistent map-switching image."""
    layout = layout or layout_model.load_layout()
    checksum_layout = checksum_layout or canonical_checksums.LAYOUT
    source_bytes = bytes(source)
    image_rom = stock_image.rom if stock_image is not None else layout.rom
    image = romkit.Image(image_rom, source_name, source_bytes)
    try:
        source_verification = rom_checksums.require_valid(
            source_bytes, checksum_layout, source_name
        )
        layout_model.validate_compatible_image(layout, image, stock_image)
        composition = composer.compose(
            layout=layout,
            image=image,
            blobs=blobs or load_payloads(layout),
            source_policy="compatible",
            stock_image=stock_image,
            cruise_free_config=cruise_free_config,
            eeprom_config=eeprom_config,
        )
        patched = rom_checksums.recalculate(composition.data, checksum_layout)
        output_verification = rom_checksums.require_valid(
            patched, checksum_layout, "map-switching output"
        )
    except (rom_checksums.ChecksumError, ValueError) as error:
        raise PatchError(str(error)) from error

    _validate_slot_initialization(layout, source_bytes, patched)
    final_changed_bytes, permitted_write_bytes = _validate_preservation(
        layout, source_bytes, patched, checksum_layout
    )
    checksum_offsets = rom_checksums.checksum_byte_offsets(checksum_layout)
    checksum_changed_bytes = sum(
        source_bytes[offset] != patched[offset] for offset in checksum_offsets
    )
    return PatchResult(
        data=patched,
        source_sha256=sha256(source_bytes),
        output_sha256=sha256(patched),
        source_checksums=source_verification.stored,
        output_checksums=output_verification.stored,
        composition_changed_bytes=composition.changed_bytes,
        final_changed_bytes=final_changed_bytes,
        permitted_write_bytes=permitted_write_bytes,
        checksum_changed_bytes=checksum_changed_bytes,
    )


def _artifact_identical(path: Path, content: bytes, kind: str) -> bool:
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        return False
    if current != content:
        raise PatchError(f"existing {kind} differs: {path}")
    return True


def _stage_artifact(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as output:
            staged_path = Path(output.name)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
    except Exception:
        if staged_path is not None:
            staged_path.unlink(missing_ok=True)
        raise
    if staged_path.read_bytes() != content:
        staged_path.unlink(missing_ok=True)
        raise PatchError(f"staged output artifact differs: {path}")
    return staged_path


def _rollback_published(
    created: Sequence[Path],
    staged: Mapping[Path, Path],
    artifacts: Mapping[Path, bytes],
) -> None:
    for path in reversed(created):
        try:
            current = path.lstat()
            original = staged[path].stat()
            if (current.st_dev, current.st_ino) == (
                original.st_dev,
                original.st_ino,
            ) and path.read_bytes() == artifacts[path]:
                path.unlink()
        except FileNotFoundError:
            pass


def publish_artifacts(
    artifacts: Mapping[Path, bytes],
    rom_path: Path,
    *,
    kind: str = "output artifact",
) -> tuple[Path, ...]:
    """Stage and read back every missing file, then publish the ROM last."""
    missing = {
        path: content
        for path, content in artifacts.items()
        if not _artifact_identical(path, content, kind)
    }
    staged: dict[Path, Path] = {}
    created: list[Path] = []
    try:
        for path, content in missing.items():
            staged[path] = _stage_artifact(path, content)

        order = [path for path in staged if path != rom_path]
        if rom_path in staged:
            order.append(rom_path)
        for path in order:
            try:
                os.link(staged[path], path)
            except FileExistsError as error:
                if not _artifact_identical(path, artifacts[path], kind):
                    raise PatchError(f"existing {kind} differs: {path}") from error
            else:
                created.append(path)
    except Exception:
        _rollback_published(created, staged, artifacts)
        raise
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)
    return tuple(created)


_publish_artifacts = publish_artifacts


def write_output(path: str | Path, image: bytes) -> bool:
    """Create a complete output exclusively or accept an identical file."""
    path = Path(path)
    return bool(publish_artifacts({path: image}, path, kind="output"))


def write_md5_sidecar(path: str | Path, image: bytes) -> bool:
    path = Path(path)
    sidecar = path.with_name(f"{path.name}.md5")
    content = f"{md5(image)} *{path.name}\n".encode("ascii")
    return bool(publish_artifacts({sidecar: content}, sidecar, kind="MD5 sidecar"))


def write_output_with_md5(path: str | Path, image: bytes) -> bool:
    """Publish a complete ROM only after its MD5 sidecar is available."""
    path = Path(path)
    sidecar = path.with_name(f"{path.name}.md5")
    artifacts = {
        path: image,
        sidecar: f"{md5(image)} *{path.name}\n".encode("ascii"),
    }
    return path in publish_artifacts(artifacts, path)


def _blob_argument(text: str) -> tuple[str, Path]:
    key, separator, value = text.partition("=")
    if not separator or not key or not value:
        raise argparse.ArgumentTypeError("expected KEY=PATH")
    return key, Path(value)


def _format_checksums(values: rom_checksums.ChecksumValues) -> str:
    return ",".join(f"{name}={value:#x}" for name, value in values.items())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="compatible JK08A input ROM")
    parser.add_argument(
        "--output",
        type=Path,
        help="output path; defaults to INPUT-map-switching.bin",
    )
    parser.add_argument(
        "--payloads",
        type=Path,
        default=DEFAULT_PAYLOADS,
        help="tracked machine-code payload bundle",
    )
    parser.add_argument(
        "--blob",
        action="append",
        type=_blob_argument,
        default=[],
        metavar="KEY=PATH",
        help="optional independently rebuilt raw blob override",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="compose and verify without writing files",
    )
    args = parser.parse_args(argv)

    layout = layout_model.load_layout()
    try:
        source = args.input.read_bytes()
        blobs = load_payloads(layout, args.payloads)
        blobs.update(load_blob_overrides(layout, args.blob))
        result = patch_image(
            source,
            layout=layout,
            blobs=blobs,
            source_name=str(args.input),
        )
    except (OSError, PatchError) as error:
        parser.error(str(error))

    print(f"status=PASS rom={layout.rom} slots={layout.slot_count} families={len(layout.families)}")
    print(f"source={args.input} source_sha256={result.source_sha256}")
    print(f"source_checksums={_format_checksums(result.source_checksums)}")
    print(
        f"output_sha256={result.output_sha256} "
        f"output_checksums={_format_checksums(result.output_checksums)}"
    )
    print(
        f"composition_changed_bytes={result.composition_changed_bytes} "
        f"final_changed_bytes={result.final_changed_bytes} "
        f"permitted_write_bytes={result.permitted_write_bytes} "
        f"checksum_changed_bytes={result.checksum_changed_bytes}"
    )
    print(
        "feedback_frame_counts="
        f"{layout.feedback.default_on_frames},"
        f"{layout.feedback.default_off_frames} "
        f"feedback_state={layout.feedback.lamp_on_value}"
    )

    if args.verify_only:
        print("no ROM file was written")
        return 0

    try:
        output = args.output or default_output_path(args.input)
        if output.resolve() == args.input.resolve():
            parser.error("input and output paths must differ")
        created = write_output_with_md5(output, result.data)
    except (OSError, PatchError) as error:
        parser.error(str(error))
    print(f"output={output} status={'created' if created else 'already_exact'}")
    print(f"md5={md5(result.data)} sidecar={output.name}.md5")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
