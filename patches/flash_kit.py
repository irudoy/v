#!/usr/bin/env python3
"""Build and qualify a self-contained vehicle flash kit in one directory.

Builds the target image in memory from the registered stock ROM, optional build
profile, and optional calibration (either a calibration TOML or pure calibration
extracted directly from a previous ROM image), verifies it byte-for-byte with
``preflash.check_image`` (and firmware-scoped CI ``Verify`` unless
``--skip-ci``), and writes one clean flash-kit directory with ``SHA256SUMS.txt``
and no intermediate staging files.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import apply_calibration
from patches import build_rom
from patches import calibration_file
from patches import extract_calibration
from patches import preflash
from patches import runtime_targets
from tools.mapkit import rom_defs_pack

DEFAULT_REPO = "nulz-org/vq"
DEFAULT_STUDIO_REPO = "nulz-org/studio"


class FlashKitError(Exception):
    """Raised when a flash kit cannot be assembled or qualified."""


@dataclass(frozen=True)
class FlashKitResult:
    rom: str
    output_dir: Path
    image_path: Path
    image_sha256: str
    image_md5: str
    stock_sha256: str
    calibration_bytes: int
    file_count: int
    commit: str | None = None
    ci_run_url: str | None = None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _md5_bytes(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _copy_if_distinct(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() == dst.resolve():
        return
    shutil.copy2(src, dst)


def _download_studio_assets(
    studio_release: str,
    dashboard_dir: Path,
    *,
    studio_repo: str = DEFAULT_STUDIO_REPO,
    runner=subprocess.run,
) -> None:
    """Download packaged nulz Studio installers from a GitHub Release."""
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    studio_tag_args = [] if studio_release == "latest" else [studio_release]
    studio_cmd = [
        "gh",
        "release",
        "download",
        *studio_tag_args,
        "--repo",
        studio_repo,
        "--pattern",
        "nulz-v*-windows-x64-setup.exe",
        "--pattern",
        "nulz-v*-macos-arm64.zip",
        "--dir",
        str(dashboard_dir),
        "--clobber",
    ]
    res = runner(studio_cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise FlashKitError(
            f"failed to download nulz Studio release assets ({studio_release}): "
            f"{res.stderr.strip() or res.returncode}"
        )


def _download_release_assets(
    release: str,
    rom: str,
    dashboard_dir: Path,
    defs_dir: Path,
    *,
    repo: str = DEFAULT_REPO,
    studio_release: str | None = None,
    studio_repo: str = DEFAULT_STUDIO_REPO,
    runner=subprocess.run,
) -> None:
    """Download packaged nulz VQ plugin, optional nulz Studio installers, and ROM definitions."""
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    defs_dir.mkdir(parents=True, exist_ok=True)
    tag_args = [] if release == "latest" else [release]

    plugin_cmd = [
        "gh",
        "release",
        "download",
        *tag_args,
        "--repo",
        repo,
        "--pattern",
        "nulz-plugin-vq-v*.zip",
        "--dir",
        str(dashboard_dir),
        "--clobber",
    ]
    res = runner(plugin_cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise FlashKitError(
            f"failed to download nulz VQ plugin release asset ({release}): "
            f"{res.stderr.strip() or res.returncode}"
        )

    if studio_release is not None:
        _download_studio_assets(
            studio_release, dashboard_dir, studio_repo=studio_repo, runner=runner
        )

    with tempfile.TemporaryDirectory(prefix="vq-defs-") as tmp:
        tmp_dir = Path(tmp)
        defs_cmd = [
            "gh",
            "release",
            "download",
            *tag_args,
            "--repo",
            repo,
            "--pattern",
            "vq-defs-*.zip",
            "--dir",
            str(tmp_dir),
            "--clobber",
        ]
        res = runner(defs_cmd, cwd=ROOT, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise FlashKitError(
                f"failed to download defs release archive ({release}): "
                f"{res.stderr.strip() or res.returncode}"
            )
        archives = sorted(tmp_dir.glob("vq-defs-*.zip"))
        if not archives:
            raise FlashKitError(f"release {release} contained no vq-defs-*.zip archive")
        rom_defs_out = defs_dir / "rom-defs"
        rom_defs_out.mkdir(parents=True, exist_ok=True)
        index_member = "defs/rom-defs/index.json"
        with zipfile.ZipFile(archives[0]) as zf:
            names = set(zf.namelist())
            if index_member not in names:
                raise FlashKitError(
                    f"release archive {archives[0].name} is missing defs/rom-defs/index.json"
                )
            index_bytes = zf.read(index_member)
            index_doc = json.loads(index_bytes.decode("utf-8"))
            try:
                shards, sup_file, _exact, _upper = rom_defs_pack.parse_sharded_index(
                    index_doc, source_label=index_member
                )
            except ValueError as error:
                raise FlashKitError(
                    f"release archive {archives[0].name} has invalid rom-defs index: {error}"
                ) from error
            (rom_defs_out / rom_defs_pack.INDEX_FILENAME).write_bytes(index_bytes)
            needed = [fname for fname, _roms in shards]
            if sup_file is not None:
                needed.append(sup_file)
            for fname in needed:
                member = f"defs/rom-defs/{fname}"
                if member not in names:
                    raise FlashKitError(f"release archive {archives[0].name} is missing {member}")
                (rom_defs_out / fname).write_bytes(zf.read(member))


def _copy_local_defs(rom: str, defs_dir: Path) -> None:
    defs_root = ROOT / "defs" / "rom-defs"
    index_path = defs_root / rom_defs_pack.INDEX_FILENAME
    if not index_path.is_file():
        raise FlashKitError(
            f"missing required local sharded definition pack {index_path} for {rom}"
        )
    index_doc = json.loads(index_path.read_text(encoding="utf-8"))
    try:
        shards, sup_file, _exact, _upper = rom_defs_pack.parse_sharded_index(
            index_doc, source_label=str(index_path)
        )
    except ValueError as error:
        raise FlashKitError(
            f"invalid local sharded definition index {index_path}: {error}"
        ) from error
    needed = [rom_defs_pack.INDEX_FILENAME, *(fname for fname, _roms in shards)]
    if sup_file is not None:
        needed.append(sup_file)
    missing = [name for name in needed if not (defs_root / name).is_file()]
    if missing:
        raise FlashKitError(
            f"missing required local definition file(s) under {defs_root} for {rom}: "
            + ", ".join(missing)
        )
    rom_defs_out = defs_dir / "rom-defs"
    rom_defs_out.mkdir(parents=True, exist_ok=True)
    for name in needed:
        _copy_if_distinct(defs_root / name, rom_defs_out / name)


def write_sha256sums(output_dir: Path) -> list[tuple[str, str]]:
    """Write ``SHA256SUMS.txt`` covering every file under ``output_dir``."""
    files = sorted(
        path.relative_to(output_dir)
        for path in output_dir.rglob("*")
        if path.is_file() and path.name not in ("SHA256SUMS.txt", ".DS_Store")
    )
    entries: list[tuple[str, str]] = []
    lines: list[str] = []
    for rel in files:
        digest = _sha256_bytes((output_dir / rel).read_bytes())
        posix = rel.as_posix()
        entries.append((digest, posix))
        lines.append(f"{digest}  {posix}\n")
    (output_dir / "SHA256SUMS.txt").write_text("".join(lines), encoding="utf-8")
    return entries


def build_flash_kit(
    *,
    rom: str,
    output_dir: Path,
    name: str | None = None,
    profile_path: Path | None = None,
    calibration_path: Path | None = None,
    from_image_path: Path | None = None,
    rollbacks: tuple[Path, ...] = (),
    auto_rollback: bool = True,
    session_path: Path | None = None,
    guide_path: Path | None = None,
    release: str | None = None,
    studio_release: str | None = None,
    local_defs: bool = False,
    skip_ci: bool = False,
    repo: str = DEFAULT_REPO,
    studio_repo: str = DEFAULT_STUDIO_REPO,
    runner=subprocess.run,
) -> FlashKitResult:
    """Assemble and qualify a complete flash kit directory in one pass."""
    rom = str(rom).upper()
    if calibration_path is not None and from_image_path is not None:
        raise FlashKitError("specify either --calibration or --from-image, not both")
    if release is not None and local_defs:
        raise FlashKitError("specify either --release or --local-defs, not both")

    try:
        target = runtime_targets.load_runtime_target(rom)
    except Exception as error:
        raise FlashKitError(f"cannot load runtime target {rom}: {error}") from error

    stock_data = target.stock_image.data
    stock_path = Path(target.stock_image.path)
    if not stock_path.is_absolute():
        stock_path = ROOT / stock_path

    try:
        if profile_path is not None:
            profile = build_rom.load_profile(profile_path)
            if profile.rom != rom:
                raise FlashKitError(f"profile {profile_path} targets {profile.rom}, not {rom}")
        else:
            profile = build_rom.builtin_profile(rom)
    except (build_rom.BuildError, OSError) as error:
        raise FlashKitError(f"invalid profile: {error}") from error

    image_stem = name or f"{rom}-{profile.name}"

    cal_obj = None
    cal_text = None
    try:
        if calibration_path is not None:
            cal_obj = calibration_file.load(calibration_path)
            cal_text = calibration_path.read_text(encoding="utf-8")
        elif from_image_path is not None:
            prev_bytes = from_image_path.read_bytes()
            extraction = extract_calibration.extract(
                prev_bytes, rom=rom, source_name=str(from_image_path)
            )
            cal_obj = replace(extraction.calibration, settings=())
            cal_text = calibration_file.dumps(cal_obj)
    except (
        OSError,
        calibration_file.CalibrationFileError,
        extract_calibration.ExtractionError,
    ) as error:
        raise FlashKitError(f"calibration error: {error}") from error

    try:
        built = build_rom.build_image(
            stock_data, rom=rom, profile=profile, source_name=stock_path.name
        )
        final_data = built.data
        if cal_obj is not None:
            final_data = apply_calibration.apply(
                final_data, cal_obj, source_name=f"{image_stem} base"
            ).data
    except (build_rom.BuildError, apply_calibration.ApplicationError) as error:
        raise FlashKitError(f"ROM build failed: {error}") from error

    try:
        report = preflash.check_image(final_data, rom)
    except preflash.PreflashError as error:
        raise FlashKitError(f"image qualification failed: {error}") from error

    commit = None
    ci_run_url = None
    if not skip_ci:
        try:
            commit, run = preflash.qualify_firmware_ci(runner)
            ci_run_url = run.get("url")
        except preflash.PreflashError as error:
            raise FlashKitError(f"CI qualification failed: {error}") from error

    if session_path is not None:
        try:
            json.loads(session_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise FlashKitError(f"invalid session JSON {session_path}: {error}") from error

    output_dir = Path(output_dir)
    firmware_dir = output_dir / "firmware"
    dashboard_dir = output_dir / "dashboard"
    defs_dir = output_dir / "defs"
    firmware_dir.mkdir(parents=True, exist_ok=True)

    image_path = firmware_dir / f"{image_stem}.bin"
    image_path.write_bytes(final_data)
    if profile_path is not None:
        _copy_if_distinct(profile_path, firmware_dir / f"{image_stem}.toml")
    if cal_text is not None:
        (firmware_dir / f"{image_stem}.calibration.toml").write_text(cal_text, encoding="utf-8")

    _copy_if_distinct(stock_path, firmware_dir / stock_path.name)

    rollback_paths = list(rollbacks)
    if from_image_path is not None and auto_rollback:
        rollback_paths.insert(0, from_image_path)
    seen_rollbacks: set[str] = {image_path.name, stock_path.name}
    for rb in rollback_paths:
        if not rb.is_file():
            raise FlashKitError(f"rollback image does not exist: {rb}")
        if rb.name not in seen_rollbacks:
            _copy_if_distinct(rb, firmware_dir / rb.name)
            seen_rollbacks.add(rb.name)

    if release is not None:
        _download_release_assets(
            release,
            rom,
            dashboard_dir,
            defs_dir,
            repo=repo,
            studio_release=studio_release,
            studio_repo=studio_repo,
            runner=runner,
        )
    else:
        if local_defs:
            _copy_local_defs(rom, defs_dir)
        if studio_release is not None:
            _download_studio_assets(
                studio_release, dashboard_dir, studio_repo=studio_repo, runner=runner
            )

    if session_path is not None:
        _copy_if_distinct(session_path, dashboard_dir / session_path.name)

    if guide_path is not None:
        if not guide_path.is_file():
            raise FlashKitError(f"guide file does not exist: {guide_path}")
        _copy_if_distinct(guide_path, output_dir / guide_path.name)

    checksums = write_sha256sums(output_dir)
    return FlashKitResult(
        rom=rom,
        output_dir=output_dir,
        image_path=image_path,
        image_sha256=report.sha256,
        image_md5=_md5_bytes(final_data),
        stock_sha256=report.stock_sha256,
        calibration_bytes=report.calibration_bytes,
        file_count=len(checksums),
        commit=commit,
        ci_run_url=ci_run_url,
    )


def main(argv=None, runner=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rom", required=True, choices=runtime_targets.SUPPORTED_ROMS)
    parser.add_argument("--output-dir", required=True, type=Path, help="target flash-kit directory")
    parser.add_argument("--name", help="output image stem without .bin (default: <ROM>-<profile>)")
    parser.add_argument("--profile", type=Path, help="build profile TOML (default: built-in)")
    cal_group = parser.add_mutually_exclusive_group()
    cal_group.add_argument("--calibration", type=Path, help="pure calibration TOML to apply")
    cal_group.add_argument(
        "--from-image",
        type=Path,
        help="extract pure calibration from this previous ROM image and include it as rollback",
    )
    parser.add_argument(
        "--rollback",
        type=Path,
        action="append",
        default=[],
        help="additional rollback .bin image to copy into firmware/ (repeatable)",
    )
    parser.add_argument(
        "--no-auto-rollback",
        action="store_true",
        help="do not automatically copy --from-image into firmware/",
    )
    parser.add_argument(
        "--session", type=Path, help="dashboard session JSON to include in dashboard/"
    )
    parser.add_argument(
        "--guide", type=Path, help="rollout/acceptance guide Markdown to include at kit root"
    )
    defs_group = parser.add_mutually_exclusive_group()
    defs_group.add_argument(
        "--release",
        help="GitHub Release tag (or 'latest') to download the nulz VQ plugin and ROM defs from",
    )
    defs_group.add_argument(
        "--local-defs",
        action="store_true",
        help="copy local defs/ files for the target ROM instead of downloading a release",
    )
    parser.add_argument(
        "--studio-release",
        help="optional GitHub Release tag (or 'latest') to download nulz Studio installers from",
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repo for --release downloads")
    parser.add_argument(
        "--studio-repo",
        default=DEFAULT_STUDIO_REPO,
        help="GitHub repo for --studio-release downloads",
    )
    parser.add_argument(
        "--skip-ci",
        action="store_true",
        help="skip git/CI Verify check (still runs full in-memory binary rebuild verification)",
    )
    args = parser.parse_args(argv)
    try:
        result = build_flash_kit(
            rom=args.rom,
            output_dir=args.output_dir,
            name=args.name,
            profile_path=args.profile,
            calibration_path=args.calibration,
            from_image_path=args.from_image,
            rollbacks=tuple(args.rollback),
            auto_rollback=not args.no_auto_rollback,
            session_path=args.session,
            guide_path=args.guide,
            release=args.release,
            studio_release=args.studio_release,
            local_defs=args.local_defs,
            skip_ci=args.skip_ci,
            repo=args.repo,
            studio_repo=args.studio_repo,
            runner=runner,
        )
    except FlashKitError as error:
        print(f"FLASH_KIT status=REFUSE rom={args.rom} reason={error}", file=sys.stderr)
        return 1
    extra = (
        f" commit={result.commit} ci_run={result.ci_run_url}"
        if result.commit and result.ci_run_url
        else " mode=skip-ci"
    )
    print(
        f"FLASH_KIT status=PASS rom={result.rom} dir={result.output_dir} "
        f"image={result.image_path.name} sha256={result.image_sha256} "
        f"md5={result.image_md5} calibration_bytes={result.calibration_bytes} "
        f"files={result.file_count}{extra}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
