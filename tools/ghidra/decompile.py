"""On-demand code through the primary read-only Ghidra runner.

Verified output files and their cache key replace the accepted cache together.
A failed preparation, decompiler, requested output, or promotion preserves it.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kb.repo import KbError

from kb import ghidra_preparation as preparation
from kb import repo
from tools.ghidra import program_name

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Sequence


@dataclass(frozen=True)
class _DecompileContext:
    rom_key: str
    root: Path
    project_dir: Path
    project_name: str
    program: str
    actual: str
    target: Path
    prepared: preparation.Plan | None
    key: str
    wanted: list[str]


@contextmanager
def cache_lock(target: Path) -> Generator[None, None, None]:
    """Serialize primary requests for one local output directory."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with (target.parent / f".{target.name}.decompile.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def primary_result(
    command: Sequence[str], root: Path
) -> Generator[subprocess.CompletedProcess[str], None, None]:
    """Keep the primary process log whenever output acceptance fails."""
    with tempfile.NamedTemporaryFile(
        prefix="ghidra-decompile-", suffix=".log", mode="w", delete=False
    ) as output:
        log = Path(output.name)
        try:
            result = subprocess.run(  # noqa: S603
                command, cwd=root, capture_output=True, text=True, check=False
            )
        except OSError as error:
            output.write(str(error) + "\n")
            print(f"headless Ghidra log: {log}", file=sys.stderr)
            raise
        output.write(result.stdout + result.stderr)
    try:
        yield result
    except BaseException:
        print(f"headless Ghidra log: {log}", file=sys.stderr)
        raise
    else:
        log.unlink()


def valid_output(path: Path, entry: str) -> bool:
    try:
        text = path.read_text()
    except (OSError, UnicodeError):
        return False
    return (
        text.startswith("// ")
        and f" @ {entry}  size=" in text.splitlines()[0]
        and "// decompile failed:" not in text
    )


def _resolve_entries(addresses: Iterable[str | int]) -> tuple[str, ...]:
    values = tuple(int(str(address).removeprefix("0x"), 16) for address in addresses)
    if not values or any(value < 0 or value > 0xFFFFFFFF for value in values):
        raise KbError("requested entries must be 32-bit hexadecimal addresses", code=2)
    return tuple(dict.fromkeys(f"{value:08x}" for value in values))


def _load_cache_state(target: Path, key: str) -> tuple[str | None, dict[str, str]]:
    try:
        metadata = json.loads((target / ".decompile-files.json").read_text())
        old_key: str | None = (target / ".decompile-key").read_text().strip()
    except (OSError, ValueError):
        metadata, old_key = {}, None
    if not isinstance(metadata, dict) or metadata.get("schema_version") != 1:
        metadata = {}
    raw_digests = metadata.get("files", {}) if metadata.get("key") == key and old_key == key else {}
    if not isinstance(raw_digests, dict):
        return old_key, {}
    digests = {str(name): str(digest) for name, digest in raw_digests.items()}
    return old_key, digests


def _build_command(ctx: _DecompileContext, stage: Path, missing: list[str]) -> list[str]:
    wire, receipt = stage / "preparation.tsv", stage / "preparation.json"
    if ctx.prepared is not None:
        preparation.write_plan(ctx.prepared, wire, ctx.root)
    arguments = ["-postScript", "ProgramSha256.java", str(stage / "program.sha256")]
    decomp = [name[len("decomp_") : -2] for name in missing if name.startswith("decomp_")]
    listing = [
        name[len("funclisting_") : -4] for name in missing if name.startswith("funclisting_")
    ]
    if decomp:
        arguments += ["-postScript", "DecompileFuncs.java", str(stage), *decomp]
    if listing:
        arguments += ["-postScript", "DumpFuncListing.java", str(stage), *listing]
    arguments = preparation.session(
        ctx.prepared, wire, receipt, arguments, ["program.sha256", *missing]
    )
    return [
        str(ctx.root / repo.GHIDRA_PIN),
        str(ctx.project_dir),
        ctx.project_name,
        "-process",
        ctx.program,
        "-noanalysis",
        "-readOnly",
        "-scriptPath",
        str(ctx.root / repo.GHIDRA_SCRIPTS),
        *arguments,
    ]


def _verify_stage_outputs(
    ctx: _DecompileContext,
    stage: Path,
    missing: list[str],
    result: subprocess.CompletedProcess[str],
) -> None:
    if result.returncode != 0:
        raise KbError(f"headless Ghidra failed: {result.stderr or result.stdout}")
    if not (stage / "program.sha256").is_file():
        raise KbError(f"program {ctx.program} has no recorded SHA-256; {result.stdout}")
    if (stage / "program.sha256").read_text().strip() != ctx.actual:
        raise KbError(f"program {ctx.program} holds another image")
    if ctx.prepared is not None:
        preparation.verify_receipt(
            ctx.prepared,
            stage / "preparation.json",
            ["program.sha256", *missing],
            wire=stage / "preparation.tsv",
            root=ctx.root,
        )
    for name in missing:
        entry = name.split("_")[1].split(".")[0]
        if not valid_output(stage / name, entry):
            raise KbError(f"requested output {name} is absent or unsuccessful; {result.stdout}")
    if program_name.cache_key(ctx.rom_key, ctx.program, ctx.actual, ctx.root) != ctx.key:
        raise KbError("the primary input key changed during decompilation")


def _promote_staged_cache(
    ctx: _DecompileContext,
    stage: Path,
    missing: list[str],
    old_key: str | None,
    digests: dict[str, str],
) -> None:
    target = ctx.target
    replacement = stage / "cache"
    if target.is_dir():
        shutil.copytree(target, replacement)
    else:
        replacement.mkdir()
    if old_key != ctx.key:
        for pattern in ("decomp_*.c", "funclisting_*.txt"):
            for path in replacement.glob(pattern):
                path.unlink()
        digests = {}
    for name in missing:
        shutil.copy2(stage / name, replacement / name)
        digests[name] = repo.sha256_file(stage / name)
    (replacement / ".decompile-key").write_text(ctx.key + "\n")
    (replacement / ".decompile-files.json").write_text(
        json.dumps({"schema_version": 1, "key": ctx.key, "files": digests}, sort_keys=True) + "\n"
    )
    preparation.promote_directory(replacement, target)


def decompile(  # noqa: PLR0913
    rom_key: str,
    addresses: Iterable[str | int],
    *,
    project_dir: Path | str | None = None,
    project_name: str = "vq-hr",
    program: str = "",
    outdir: Path | str | None = None,
    listings: bool = False,
    force: bool = False,
    root: Path | str = repo.ROOT,
) -> list[Path]:
    """Return checked output paths, accepting nothing on a failed primary run."""
    root_path = Path(root)
    catalog = repo.images(root_path)
    if rom_key not in catalog:
        raise KbError(f"unknown registered ROM {rom_key!r}", code=2)
    image = catalog[rom_key]
    actual = hashlib.sha256(image.path.read_bytes()).hexdigest()
    if actual != image.sha256:
        raise KbError(f"registered {rom_key} image differs from its catalog digest")
    resolved_project_dir = Path(
        project_dir
        or os.environ.get("GHIDRA_PROJECT_DIR")
        or Path("~/tools/ghidra-projects").expanduser()
    )
    resolved_program = program or program_name.resolve(
        rom_key, image.path.name, program_name.read_index(resolved_project_dir, project_name)
    )
    entries = _resolve_entries(addresses)
    target = Path(outdir or resolved_project_dir / f"export-{rom_key}").expanduser().absolute()
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise KbError(f"{target}: code cache must be a nonsymlink directory")
    layout = next(
        (item for item in repo.layouts(root_path).values() if item.image == rom_key), None
    )
    prepared = preparation.plan(layout.id, root_path) if layout else None
    key = program_name.cache_key(rom_key, resolved_program, actual, root_path)
    wanted = [
        name
        for entry in entries
        for name in (
            [f"decomp_{entry}.c", f"funclisting_{entry}.txt"] if listings else [f"decomp_{entry}.c"]
        )
    ]
    ctx = _DecompileContext(
        rom_key=rom_key,
        root=root_path,
        project_dir=resolved_project_dir,
        project_name=project_name,
        program=resolved_program,
        actual=actual,
        target=target,
        prepared=prepared,
        key=key,
        wanted=wanted,
    )
    with cache_lock(target):
        old_key, digests = _load_cache_state(target, key)
        missing = [
            name
            for name in wanted
            if force
            or name not in digests
            or not valid_output(target / name, name.split("_")[1].split(".")[0])
            or repo.sha256_file(target / name) != digests[name]
        ]
        if not missing:
            return [target / name for name in wanted]
        with tempfile.TemporaryDirectory(
            prefix="ghidra-decompile-stage-", dir=target.parent
        ) as temporary:
            stage = Path(temporary)
            command = _build_command(ctx, stage, missing)
            with primary_result(command, root_path) as result:
                _verify_stage_outputs(ctx, stage, missing, result)
                _promote_staged_cache(ctx, stage, missing, old_key, digests)
        return [target / name for name in wanted]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("-r", dest="rom", default="JK08A")
    parser.add_argument("-p", dest="program", default="")
    parser.add_argument("-o", dest="outdir")
    parser.add_argument("-l", dest="listings", action="store_true")
    parser.add_argument("-f", dest="force", action="store_true")
    parser.add_argument("addresses", nargs="+")
    args = parser.parse_args(argv)
    try:
        paths = decompile(
            args.rom,
            args.addresses,
            program=args.program,
            outdir=args.outdir,
            listings=args.listings,
            force=args.force,
            project_name=os.environ.get("GHIDRA_PROJECT_NAME", "vq-hr"),
        )
    except (KbError, LookupError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return int(getattr(error, "code", 1))
    else:
        for path in paths:
            print(path)
        return 0


if __name__ == "__main__":
    sys.exit(main())
