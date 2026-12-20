#!/usr/bin/env python3
"""Archive the primary JSON and compatibility RomRaider definitions at HEAD."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib
import zipfile


ROOT = Path(__file__).resolve().parents[2]


def build_package(output, *, force=False, root=ROOT):
    output = Path(output)
    if output.exists() and not force:
        raise FileExistsError(f"output already exists: {output}")

    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=root, text=True
    ).strip()

    def read_blob(path):
        return subprocess.check_output(["git", "cat-file", "blob", f"{commit}:{path}"], cwd=root)

    def read_optional_blob(path):
        result = subprocess.run(
            ["git", "cat-file", "blob", f"{commit}:{path}"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        return result.stdout if result.returncode == 0 else None

    identities = tomllib.loads(read_blob("defs/rom-identities.toml").decode("utf-8"))
    canonical_by_rom = {}
    homology_blob = read_optional_blob("rom-images/homology.toml")
    if homology_blob is not None:
        homology = tomllib.loads(homology_blob.decode("utf-8"))
        for family in (homology.get("family") or {}).values():
            if family.get("kind") == "exact-code" and family.get("same_address_inheritance"):
                canonical = str(family["canonical"])
                for member in family.get("members") or ():
                    canonical_by_rom[str(member)] = canonical

    members = {
        "defs/README.md": read_blob("defs/README.md"),
        "defs/vq-rom-defs.json": read_blob("defs/vq-rom-defs.json"),
    }
    seen_xmls = set()
    for rom in identities["rom"]:
        xml_rom = canonical_by_rom.get(rom, rom)
        if xml_rom in seen_xmls:
            continue
        seen_xmls.add(xml_rom)
        path = f"defs/{xml_rom}.xml"
        members[path] = read_blob(path)

    members["VERSION.txt"] = f"{commit}\n".encode("ascii")
    manifest = {
        "commit": commit,
        "sha256": {path: hashlib.sha256(data).hexdigest() for path, data in members.items()},
    }
    members["MANIFEST.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="defs-", dir=output.parent) as directory:
        temporary = Path(directory) / output.name
        with zipfile.ZipFile(temporary, "w") as archive:
            for path, data in sorted(members.items()):
                member = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
                member.create_system = 3
                member.external_attr = 0o100644 << 16
                archive.writestr(member, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        if force:
            os.replace(temporary, output)
        else:
            os.link(temporary, output)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    output = build_package(args.output, force=args.force)
    print(f"status=PASS output={output} bytes={output.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
