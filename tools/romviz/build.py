"""Generate a multi-file interactive ROM atlas with lazy script chunks."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.romviz import model

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

HERE = Path(__file__).resolve().parent
DEFAULT_OUTPUT = model.ROOT / "tmp" / "romviz" / "rom-atlas"
SCRIPTS = ("loader.js", "shell.js", "architecture.js", "app.js")
ASSETS = ("app.css", *SCRIPTS)
SCHEMA_VERSION = 2
FUNCTION_KINDS = frozenset({"reviewed-function", "function-structure"})


def _safe_json(value: object) -> str:
    return (
        json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _chunk_script(key: str, payload: object) -> str:
    return f"window.__ROMVIZ_CHUNK__({_safe_json(key)},{_safe_json(payload)});\n"


def _safe_filename(key: object) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(key)).strip("_") or "chunk"


def _rom_summary(rom: Mapping[str, Any]) -> dict[str, Any]:
    patch_layer = rom.get("patchLayer") or {
        "defaultProfile": "stock",
        "profiles": [{"id": "stock", "label": "Stock", "hasPatches": False, "patches": []}],
        "patches": [],
    }
    return {
        "id": rom["id"],
        "label": rom["label"],
        "size": rom["size"],
        "sha256": rom["sha256"],
        "image": rom["image"],
        "metadata": rom["metadata"],
        "identity": rom["identity"],
        "registry": rom["registry"],
        "layout": rom["layout"],
        "family": rom["family"],
        "counts": rom["counts"],
        "reviewedFunctions": rom["reviewedFunctions"],
        "structuralFunctions": rom["structuralFunctions"],
        "warnings": rom["warnings"],
        "architecture": rom["architecture"],
        "defaultProfile": patch_layer["defaultProfile"],
        "profiles": patch_layer["profiles"],
        "patches": patch_layer["patches"],
    }


def _strip_binding_image(obj: dict[str, Any], rom_id: str) -> dict[str, Any] | None:
    binding = obj.get("binding")
    if binding is None:
        return obj
    if not isinstance(binding, dict):
        return None
    if binding.get("images"):
        return None
    if "image" not in binding or binding["image"] != rom_id:
        return None
    stripped_binding = {key: value for key, value in binding.items() if key != "image"}
    return {**obj, "binding": stripped_binding}


def _load_assets(prefix: str) -> tuple[dict[str, str], str]:
    files: dict[str, str] = {}
    asset_hash = hashlib.sha256()
    for name in ASSETS:
        content = (HERE / name).read_text(encoding="utf-8")
        files[f"{prefix}assets/{name}"] = content
        asset_hash.update(name.encode("utf-8"))
        asset_hash.update(content.encode("utf-8"))
    return files, asset_hash.hexdigest()[:12]


def _shared_layout_functions(
    group: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    candidates: dict[str, dict[str, dict[str, Any]]] = {}
    for rom in group:
        rom_id = rom["id"]
        per_rom: dict[str, dict[str, Any]] = {}
        for obj in rom.get("objects", ()):
            if obj.get("kind") not in FUNCTION_KINDS:
                continue
            stripped = _strip_binding_image(obj, rom_id)
            if stripped is not None:
                per_rom[obj["id"]] = stripped
        candidates[rom_id] = per_rom
    first_id = group[0]["id"]
    shared_funcs: list[dict[str, Any]] = []
    shared_ids: set[str] = set()
    for obj_id, stripped in candidates[first_id].items():
        if all(candidates[other["id"]].get(obj_id) == stripped for other in group[1:]):
            shared_funcs.append(stripped)
            shared_ids.add(obj_id)
    return shared_funcs, shared_ids


def _build_function_chunks(
    roms: Sequence[dict[str, Any]], prefix: str
) -> tuple[dict[str, str], dict[str, str], dict[str, set[str]]]:
    by_layout: dict[str, list[dict[str, Any]]] = {}
    for rom in roms:
        layout = rom.get("layout") or ""
        if layout:
            by_layout.setdefault(layout, []).append(rom)

    files: dict[str, str] = {}
    function_chunks: dict[str, str] = {}
    shared_by_layout: dict[str, set[str]] = {}
    for layout, group in sorted(by_layout.items()):
        shared_funcs, shared_ids = _shared_layout_functions(group)
        if shared_funcs:
            filename = f"{_safe_filename(layout)}.js"
            rel_path = f"{prefix}data/functions/{filename}"
            files[rel_path] = _chunk_script(f"functions:{layout}", shared_funcs)
            function_chunks[layout] = rel_path
            shared_by_layout[layout] = shared_ids
    return files, function_chunks, shared_by_layout


def _build_rom_chunks(
    roms: Sequence[dict[str, Any]],
    shared_by_layout: Mapping[str, set[str]],
    prefix: str,
) -> tuple[dict[str, str], dict[str, str]]:
    files: dict[str, str] = {}
    rom_chunks: dict[str, str] = {}
    for rom in roms:
        layout = rom.get("layout") or ""
        shared_ids = shared_by_layout.get(layout)
        if shared_ids is not None:
            remaining = [obj for obj in rom["objects"] if obj["id"] not in shared_ids]
            if len(remaining) < len(rom["objects"]):
                rom_payload = {**rom, "objects": remaining, "functionsChunk": layout}
            else:
                rom_payload = rom
        else:
            rom_payload = rom
        filename = f"{_safe_filename(rom['id'])}.js"
        rel_path = f"{prefix}data/roms/{filename}"
        files[rel_path] = _chunk_script(f"rom:{rom['id']}", rom_payload)
        rom_chunks[rom["id"]] = rel_path
    return files, rom_chunks


def build_bundle_files(
    atlas: Mapping[str, Any], asset_prefix: str = ""
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Return relative file paths and UTF-8 contents for the lazy multi-file bundle."""
    prefix = asset_prefix.rstrip("/") + "/" if asset_prefix else ""
    files, build_hash = _load_assets(prefix)

    func_files, function_chunks, shared_by_layout = _build_function_chunks(atlas["roms"], prefix)
    files.update(func_files)

    rom_files, rom_chunks = _build_rom_chunks(atlas["roms"], shared_by_layout, prefix)
    files.update(rom_files)

    arch_chunks: dict[str, str] = {}
    for view_key, arch_model in sorted(atlas.get("architectures", {}).items()):
        filename = f"{_safe_filename(view_key)}.js"
        rel_path = f"{prefix}data/arch/{filename}"
        files[rel_path] = _chunk_script(f"arch:{view_key}", arch_model)
        arch_chunks[view_key] = rel_path

    coverage_chunk: str | None = None
    if atlas.get("coverage") is not None:
        coverage_chunk = f"{prefix}data/coverage.js"
        files[coverage_chunk] = _chunk_script("coverage", atlas["coverage"])

    manifest_payload: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "buildHash": build_hash,
        "layers": atlas["layers"],
        "roms": [_rom_summary(rom) for rom in atlas["roms"]],
        "chunks": {
            "roms": rom_chunks,
            "functions": function_chunks,
            "architectures": arch_chunks,
            "coverage": coverage_chunk,
        },
    }
    manifest_rel = f"{prefix}data/manifest.js"
    files[manifest_rel] = _chunk_script("manifest", manifest_payload)

    template = (HERE / "app.html").read_text(encoding="utf-8")
    replacements = {
        "__ROMVIZ_ASSET_PREFIX__": prefix,
        "__ROMVIZ_MANIFEST_SRC__": manifest_rel,
    }
    for marker, value in replacements.items():
        if marker not in template:
            raise model.ModelError(f"template marker {marker!r} is missing")
        template = template.replace(marker, value)
    return template, files, manifest_payload


def _atomic_write_text(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_directory_bundle(
    bundle_dir: Path | str,
    entry_name: str,
    html_text: str,
    files: Mapping[str, str],
) -> None:
    bundle_path = Path(bundle_dir).resolve()
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    staged = bundle_path.with_name(f".{bundle_path.name}.{os.getpid()}.tmp")
    backup = bundle_path.with_name(f".{bundle_path.name}.{os.getpid()}.bak")
    if staged.exists():
        shutil.rmtree(staged)
    try:
        staged.mkdir(parents=True, exist_ok=True)
        (staged / entry_name).write_text(html_text, encoding="utf-8")
        for rel_path, content in files.items():
            target = staged / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        if bundle_path.exists():
            if backup.exists():
                shutil.rmtree(backup) if backup.is_dir() else backup.unlink()
            bundle_path.replace(backup)
        staged.replace(bundle_path)
    except Exception:
        if not bundle_path.exists() and backup.exists():
            backup.replace(bundle_path)
        raise
    finally:
        if staged.exists():
            shutil.rmtree(staged, ignore_errors=True)
        if backup.exists():
            if backup.is_dir():
                shutil.rmtree(backup, ignore_errors=True)
            else:
                backup.unlink(missing_ok=True)


def _write_sidecar_bundle(output: Path, atlas: Mapping[str, Any]) -> None:
    sidecar_name = f"{output.stem}_files"
    html_text, files, _ = build_bundle_files(atlas, asset_prefix=sidecar_name)
    sidecar_dir = output.parent / sidecar_name
    sidecar_files = {
        rel_path.removeprefix(f"{sidecar_name}/"): content for rel_path, content in files.items()
    }
    staged_sidecar = sidecar_dir.with_name(f".{sidecar_dir.name}.{os.getpid()}.tmp")
    backup_sidecar = sidecar_dir.with_name(f".{sidecar_dir.name}.{os.getpid()}.bak")
    if staged_sidecar.exists():
        shutil.rmtree(staged_sidecar)
    try:
        staged_sidecar.mkdir(parents=True, exist_ok=True)
        for rel_path, content in sidecar_files.items():
            target = staged_sidecar / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        if sidecar_dir.exists():
            if backup_sidecar.exists():
                shutil.rmtree(backup_sidecar)
            sidecar_dir.replace(backup_sidecar)
        staged_sidecar.replace(sidecar_dir)
        _atomic_write_text(output, html_text)
    except Exception:
        if not sidecar_dir.exists() and backup_sidecar.exists():
            backup_sidecar.replace(sidecar_dir)
        raise
    finally:
        if staged_sidecar.exists():
            shutil.rmtree(staged_sidecar, ignore_errors=True)
        if backup_sidecar.exists():
            shutil.rmtree(backup_sidecar, ignore_errors=True)


def _write_html_bundle(output: Path, atlas: Mapping[str, Any]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.name == "index.html":
        html_text, files, _ = build_bundle_files(atlas, asset_prefix="")
        for rel_path, content in files.items():
            target = output.parent / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        _atomic_write_text(output, html_text)
        return
    _write_sidecar_bundle(output, atlas)


def write_atlas(
    manifests: Sequence[str | Path] | None,
    output: Path | str = DEFAULT_OUTPUT,
) -> tuple[Path, dict[str, Any]]:
    """Build the atlas bundle and replace the target atomically."""
    output_path = Path(output).resolve()
    if manifests is None or not manifests or [str(v).strip().lower() for v in manifests] == ["all"]:
        model.validate_manifest_completeness()
    atlas = model.build_atlas(manifests)
    if output_path.suffix.lower() in {".html", ".htm"}:
        _write_html_bundle(output_path, atlas)
        return output_path, atlas

    html_text, files, _ = build_bundle_files(atlas, asset_prefix="")
    _write_directory_bundle(output_path, "index.html", html_text, files)
    return output_path, atlas


def summary(atlas: Mapping[str, Any]) -> str:
    """Return the one-line inventory printed after a build or check."""
    roms = ", ".join(f"{rom['id']}={len(rom['objects'])} objects" for rom in atlas["roms"])
    architectures = ", ".join(
        f"{key}={len(value['blocks'])} blocks, {len(value['chains'])} chains"
        for key, value in atlas["architectures"].items()
    )
    return f"{roms}; architecture {architectures or 'none'}"


def _serve(path: Path, port: int) -> None:
    serve_dir = path if path.is_dir() else path.parent
    entry = "index.html" if path.is_dir() else path.name

    class AtlasHandler(SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            print(format % args)

    handler = partial(AtlasHandler, directory=str(serve_dir))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    print(f"serving http://127.0.0.1:{port}/{entry}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate a multi-file interactive ROM address-space atlas."
    )
    parser.add_argument(
        "rom",
        nargs="*",
        help="ROM label, manifest path, or all (default: all registered ROMs)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"output bundle directory or HTML path (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--serve",
        type=int,
        metavar="PORT",
        help="serve the generated bundle on 127.0.0.1 until interrupted",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate selected inputs without writing an atlas",
    )
    args = parser.parse_args(argv)
    if args.check and args.serve:
        parser.error("--check and --serve cannot be combined")
    output: Path | None = None
    if args.check:
        if not args.rom or [str(v).strip().lower() for v in args.rom] == ["all"]:
            model.validate_manifest_completeness()
        atlas = model.build_atlas(args.rom)
        print(f"validated ROM atlas inputs ({summary(atlas)})")
    else:
        output, atlas = write_atlas(args.rom, args.output)
        print(f"wrote {output} ({summary(atlas)})")
    if args.serve and output is not None:
        _serve(output, args.serve)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
