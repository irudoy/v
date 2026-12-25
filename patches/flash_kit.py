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
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tools" / "romcore" / "src", ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from romcore import rom_defs_pack  # noqa: E402

from patches import (  # noqa: E402
    apply_calibration,
    build_rom,
    calibration_file,
    extract_calibration,
    preflash,
    runtime_targets,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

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


@dataclass(frozen=True)
class _ReleaseDownloadOptions:
    release: str
    repo: str = DEFAULT_REPO
    studio_release: str | None = None
    studio_repo: str = DEFAULT_STUDIO_REPO


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _md5_bytes(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _copy_if_distinct(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() == dst.resolve():
        return
    shutil.copy2(src, dst)


def _stderr_detail(stderr: str | bytes | None, returncode: int) -> str | int:
    if isinstance(stderr, str):
        return stderr.strip() or returncode
    return returncode


def _download_studio_assets(
    studio_release: str,
    dashboard_dir: Path,
    *,
    studio_repo: str = DEFAULT_STUDIO_REPO,
    runner: preflash.CommandRunner = subprocess.run,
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
            f"{_stderr_detail(res.stderr, res.returncode)}"
        )


def _download_release_assets(
    options: _ReleaseDownloadOptions,
    dashboard_dir: Path,
    defs_dir: Path,
    *,
    runner: preflash.CommandRunner = subprocess.run,
) -> None:
    """Download packaged nulz VQ plugin, optional nulz Studio installers, and ROM definitions."""
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    defs_dir.mkdir(parents=True, exist_ok=True)
    tag_args = [] if options.release == "latest" else [options.release]

    plugin_cmd = [
        "gh",
        "release",
        "download",
        *tag_args,
        "--repo",
        options.repo,
        "--pattern",
        "nulz-plugin-vq-v*.zip",
        "--dir",
        str(dashboard_dir),
        "--clobber",
    ]
    res = runner(plugin_cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise FlashKitError(
            f"failed to download nulz VQ plugin release asset ({options.release}): "
            f"{_stderr_detail(res.stderr, res.returncode)}"
        )

    if options.studio_release is not None:
        _download_studio_assets(
            options.studio_release,
            dashboard_dir,
            studio_repo=options.studio_repo,
            runner=runner,
        )

    with tempfile.TemporaryDirectory(prefix="vq-defs-") as tmp:
        tmp_dir = Path(tmp)
        defs_cmd = [
            "gh",
            "release",
            "download",
            *tag_args,
            "--repo",
            options.repo,
            "--pattern",
            "vq-defs-*.zip",
            "--dir",
            str(tmp_dir),
            "--clobber",
        ]
        res = runner(defs_cmd, cwd=ROOT, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise FlashKitError(
                f"failed to download defs release archive ({options.release}): "
                f"{_stderr_detail(res.stderr, res.returncode)}"
            )
        archives = sorted(tmp_dir.glob("vq-defs-*.zip"))
        if not archives:
            raise FlashKitError(f"release {options.release} contained no vq-defs-*.zip archive")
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


def _load_profile(rom: str, profile_path: Path | None) -> build_rom.Profile:
    try:
        if profile_path is not None:
            profile = build_rom.load_profile(profile_path)
            if profile.rom != rom:
                raise FlashKitError(f"profile {profile_path} targets {profile.rom}, not {rom}")
            return profile
        return build_rom.builtin_profile(rom)
    except (build_rom.BuildError, OSError) as error:
        raise FlashKitError(f"invalid profile: {error}") from error


def _load_calibration(
    rom: str,
    calibration_path: Path | None,
    from_image_path: Path | None,
) -> tuple[calibration_file.CalibrationFile | None, str | None]:
    try:
        if calibration_path is not None:
            return calibration_file.load(calibration_path), calibration_path.read_text(
                encoding="utf-8"
            )
        if from_image_path is not None:
            prev_bytes = from_image_path.read_bytes()
            extraction = extract_calibration.extract(
                prev_bytes, rom=rom, source_name=str(from_image_path)
            )
            cal_obj = replace(extraction.calibration, settings=())
            return cal_obj, calibration_file.dumps(cal_obj)
    except (
        OSError,
        calibration_file.CalibrationFileError,
        extract_calibration.ExtractionError,
    ) as error:
        raise FlashKitError(f"calibration error: {error}") from error
    return None, None


def _stage_rollbacks(
    firmware_dir: Path,
    rollbacks: tuple[Path, ...],
    from_image_path: Path | None,
    *,
    auto_rollback: bool,
    existing_names: set[str],
) -> None:
    rollback_paths = list(rollbacks)
    if from_image_path is not None and auto_rollback:
        rollback_paths.insert(0, from_image_path)
    seen = set(existing_names)
    for rb in rollback_paths:
        if not rb.is_file():
            raise FlashKitError(f"rollback image does not exist: {rb}")
        if rb.name not in seen:
            _copy_if_distinct(rb, firmware_dir / rb.name)
            seen.add(rb.name)


@dataclass(frozen=True)
class _KitAssets:
    rom: str
    stock_path: Path
    image_stem: str
    profile_path: Path | None
    cal_text: str | None
    rollbacks: tuple[Path, ...]
    from_image_path: Path | None
    auto_rollback: bool
    release: str | None
    studio_release: str | None
    local_defs: bool
    repo: str
    studio_repo: str
    session_path: Path | None
    guide_path: Path | None


def _assemble_image(
    target: runtime_targets.RuntimeTarget,
    stock_name: str,
    profile: build_rom.Profile,
    cal_obj: calibration_file.CalibrationFile | None,
    *,
    image_stem: str,
) -> tuple[bytes, preflash.ImageReport]:
    rom = target.rom
    try:
        built = build_rom.build_image(
            target.stock_image.data, rom=rom, profile=profile, source_name=stock_name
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
    return final_data, report


def _qualify_ci(
    *,
    skip_ci: bool,
    runner: preflash.CommandRunner,
) -> tuple[str | None, str | None]:
    if skip_ci:
        return None, None
    try:
        commit, run = preflash.qualify_firmware_ci(runner)
    except preflash.PreflashError as error:
        raise FlashKitError(f"CI qualification failed: {error}") from error
    raw_url = run.get("url")
    return commit, (raw_url if isinstance(raw_url, str) else None)


def _stage_kit_files(
    output_dir: Path,
    final_data: bytes,
    assets: _KitAssets,
    *,
    runner: preflash.CommandRunner,
) -> Path:
    firmware_dir = output_dir / "firmware"
    dashboard_dir = output_dir / "dashboard"
    defs_dir = output_dir / "defs"
    firmware_dir.mkdir(parents=True, exist_ok=True)

    image_path = firmware_dir / f"{assets.image_stem}.bin"
    image_path.write_bytes(final_data)
    if assets.profile_path is not None:
        _copy_if_distinct(assets.profile_path, firmware_dir / f"{assets.image_stem}.toml")
    if assets.cal_text is not None:
        (firmware_dir / f"{assets.image_stem}.calibration.toml").write_text(
            assets.cal_text, encoding="utf-8"
        )
    _copy_if_distinct(assets.stock_path, firmware_dir / assets.stock_path.name)
    _stage_rollbacks(
        firmware_dir,
        assets.rollbacks,
        assets.from_image_path,
        auto_rollback=assets.auto_rollback,
        existing_names={image_path.name, assets.stock_path.name},
    )

    if assets.release is not None:
        _download_release_assets(
            _ReleaseDownloadOptions(
                release=assets.release,
                repo=assets.repo,
                studio_release=assets.studio_release,
                studio_repo=assets.studio_repo,
            ),
            dashboard_dir,
            defs_dir,
            runner=runner,
        )
    else:
        if assets.local_defs:
            _copy_local_defs(assets.rom, defs_dir)
        if assets.studio_release is not None:
            _download_studio_assets(
                assets.studio_release,
                dashboard_dir,
                studio_repo=assets.studio_repo,
                runner=runner,
            )

    if assets.session_path is not None:
        _copy_if_distinct(assets.session_path, dashboard_dir / assets.session_path.name)
    if assets.guide_path is not None:
        if not assets.guide_path.is_file():
            raise FlashKitError(f"guide file does not exist: {assets.guide_path}")
        _copy_if_distinct(assets.guide_path, output_dir / assets.guide_path.name)
    return image_path


def build_flash_kit(  # noqa: PLR0913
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
    runner: preflash.CommandRunner = subprocess.run,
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

    stock_path = Path(target.stock_image.path)
    if not stock_path.is_absolute():
        stock_path = ROOT / stock_path

    profile = _load_profile(rom, profile_path)
    image_stem = name or f"{rom}-{profile.name}"
    cal_obj, cal_text = _load_calibration(rom, calibration_path, from_image_path)
    final_data, report = _assemble_image(
        target, stock_path.name, profile, cal_obj, image_stem=image_stem
    )
    commit, ci_run_url = _qualify_ci(skip_ci=skip_ci, runner=runner)

    if session_path is not None:
        try:
            json.loads(session_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise FlashKitError(f"invalid session JSON {session_path}: {error}") from error

    output_dir = Path(output_dir)
    image_path = _stage_kit_files(
        output_dir,
        final_data,
        _KitAssets(
            rom=rom,
            stock_path=stock_path,
            image_stem=image_stem,
            profile_path=profile_path,
            cal_text=cal_text,
            rollbacks=rollbacks,
            from_image_path=from_image_path,
            auto_rollback=auto_rollback,
            release=release,
            studio_release=studio_release,
            local_defs=local_defs,
            repo=repo,
            studio_repo=studio_repo,
            session_path=session_path,
            guide_path=guide_path,
        ),
        runner=runner,
    )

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


def main(
    argv: Sequence[str] | None = None,
    runner: preflash.CommandRunner = subprocess.run,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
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
        if bool(result.commit) and bool(result.ci_run_url)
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
