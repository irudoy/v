"""Shared stage-verification and atomic artifact-publishing helpers for patches."""

from __future__ import annotations

import hashlib
import os
import tempfile
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

from romcore import rom_checksums

from patches import byte_diff
from patches.core.layout import ROOT, AddressRange

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence


class PatchError(ValueError):
    """Raised when input, payload, configuration, output, or preservation checks fail."""


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(bytes(data)).hexdigest()


def md5(data: bytes | bytearray | memoryview) -> str:
    return hashlib.md5(bytes(data), usedforsecurity=False).hexdigest()


def format_checksums(values: rom_checksums.ChecksumValues) -> str:
    return ",".join(f"{name}={value:#x}" for name, value in values.items())


def default_output_path(source: str | Path, suffix: str = "complete") -> Path:
    source_path = Path(source)
    if source_path.resolve().is_relative_to((ROOT / "rom-images").resolve()):
        raise PatchError(
            "input is under rom-images; select an explicit --output outside the stock collection"
        )
    return source_path.with_name(f"{source_path.stem}-{suffix}.bin")


def validate_source_image(
    source: bytes | bytearray | memoryview,
    checksum_layout: rom_checksums.ChecksumLayout,
    source_name: str,
    expected_source_sha256: str | None = None,
) -> tuple[bytes, str, rom_checksums.ChecksumVerification]:
    """Validate ROM length, optional expected SHA-256, and stock checksums."""
    source_bytes = bytes(source)
    if len(source_bytes) != checksum_layout.rom_size:
        raise PatchError(
            f"{source_name}: source has {len(source_bytes)} bytes, "
            f"expected {checksum_layout.rom_size}"
        )
    source_digest = sha256(source_bytes)
    if expected_source_sha256 is not None and source_digest != expected_source_sha256:
        raise PatchError(
            f"{source_name}: source SHA-256 is {source_digest}, expected {expected_source_sha256}"
        )
    try:
        source_verification = rom_checksums.require_valid(
            source_bytes, checksum_layout, source_name
        )
    except rom_checksums.ChecksumError as error:
        raise PatchError(str(error)) from error
    return source_bytes, source_digest, source_verification


def final_write_offsets(
    composition_ranges: Iterable[AddressRange],
    checksum_layout: rom_checksums.ChecksumLayout,
    feature_label: str,
) -> tuple[set[int], set[int]]:
    """Return ``(permitted_offsets, checksum_offsets)`` and reject checksum overlaps."""
    composition = set(
        chain.from_iterable(range(item.start, item.end) for item in composition_ranges)
    )
    checksum = set(rom_checksums.checksum_byte_offsets(checksum_layout))
    overlap = composition & checksum
    if overlap:
        raise PatchError(f"checksum overlaps {feature_label} write set at {min(overlap):#x}")
    return composition | checksum, checksum


def verify_patched_output(
    source: bytes,
    composed: bytes,
    patched: bytes,
    *,
    write_bounds: tuple[set[int], set[int]],
    feature_label: str,
) -> tuple[int, int, int]:
    """Verify closed write preservation and checksum-only final mutation."""
    permitted, checksum_offsets = write_bounds
    changed = byte_diff.diff_offsets(source, patched)
    outside = changed - permitted
    if outside:
        raise PatchError(f"{feature_label} output changes undeclared byte at {min(outside):#x}")
    outside_checksum = byte_diff.diff_offsets(composed, patched) - checksum_offsets
    if outside_checksum:
        raise PatchError(
            f"checksum recalculation changes {feature_label} byte at {min(outside_checksum):#x}"
        )
    return len(changed), len(permitted), len(changed & checksum_offsets)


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


def write_output(path: str | Path, image: bytes) -> bool:
    """Create a complete output exclusively or accept an identical file."""
    target = Path(path)
    return bool(publish_artifacts({target: image}, target, kind="output"))


def write_md5_sidecar(path: str | Path, image: bytes) -> bool:
    target = Path(path)
    sidecar = target.with_name(f"{target.name}.md5")
    content = f"{md5(image)} *{target.name}\n".encode("ascii")
    return bool(publish_artifacts({sidecar: content}, sidecar, kind="MD5 sidecar"))


def write_output_with_md5(path: str | Path, image: bytes) -> bool:
    """Publish a complete ROM only after its MD5 sidecar is available."""
    target = Path(path)
    sidecar = target.with_name(f"{target.name}.md5")
    artifacts = {
        target: image,
        sidecar: f"{md5(image)} *{target.name}\n".encode("ascii"),
    }
    return target in publish_artifacts(artifacts, target)
