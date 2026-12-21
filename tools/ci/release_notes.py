"""Write release notes and SHA-256 checksums for the packaged build."""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tomllib
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


HEADINGS = ("Features", "Fixes", "Refactoring and KB", "Docs, CI, and other changes")
COMMIT_TYPES = {
    "feat": HEADINGS[0],
    "fix": HEADINGS[1],
    "refactor": HEADINGS[2],
    "kb": HEADINGS[2],
}
CONVENTIONAL_SUBJECT = re.compile(r"^([a-z]+)(?:\(([^()]+)\))?!?: (.+)$")


def _git_bin() -> str:
    return shutil.which("git") or "git"


def git(root: Path | str, *arguments: str) -> str:
    return subprocess.check_output(  # noqa: S603
        [_git_bin(), *arguments], cwd=root, encoding="utf-8"
    ).strip()


def previous_build(root: Path | str, commit: str) -> str | None:
    # Exclude tags of this build so a rerun has the same history boundary.
    current_tags = git(root, "tag", "--list", "build-*", "--points-at", commit).splitlines()
    exclusions = [f"--exclude={tag}" for tag in current_tags]
    result = subprocess.run(  # noqa: S603
        [
            _git_bin(),
            "describe",
            "--tags",
            "--first-parent",
            "--abbrev=0",
            "--match=build-*",
            *exclusions,
            commit,
        ],
        cwd=root,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def markdown(text: str) -> str:
    return re.sub(r"([\\`*_\[\]~])", r"\\\1", escape(text, quote=False))


def nulz_plugin_version(root: Path | str = ROOT) -> str:
    manifest = Path(root) / "tools/nulz_vq_plugin/plugin.toml"
    if not manifest.is_file():
        manifest = ROOT / "tools/nulz_vq_plugin/plugin.toml"
    raw = tomllib.loads(manifest.read_text(encoding="utf-8"))
    return str(raw["plugin"]["version"]).strip()


def write_release_notes(
    assets: Path, output: Path, *, revision: str = "HEAD", root: Path | str = ROOT
) -> None:
    commit = git(root, "rev-parse", "--verify", f"{revision}^{{commit}}")
    previous = previous_build(root, commit)
    plugin_ver = f"v{nulz_plugin_version(root)}"
    filenames = {
        "Editor definitions": f"vq-defs-{commit[:8]}.zip",
        f"nulz VQ HR / Hitachi Plugin {plugin_ver}": f"nulz-plugin-vq-{plugin_ver}.zip",
    }
    artifact_rows: list[str] = []
    checksums: list[str] = []
    for label, filename in filenames.items():
        with (assets / filename).open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        artifact_rows.append(f"| {label} | `{filename}` | `{digest}` |")
        checksums.append(f"{digest}  {filename}")

    lines = [f"Build from commit `{commit}`.", ""]
    if bool(previous):
        lines.extend([f"Changes since `{previous}`.", ""])
        history = [f"{previous}..{commit}"]
    else:
        lines.extend(["Up to 20 recent commits.", ""])
        history = ["--max-count=20", commit]

    groups: dict[str, list[str]] = {heading: [] for heading in HEADINGS}
    for entry in git(root, "log", "--format=%h%x09%s", *history).splitlines():
        short, _, subject = entry.partition("\t")
        heading = HEADINGS[-1]
        if match := CONVENTIONAL_SUBJECT.fullmatch(subject):
            kind, scope, subject = match.groups()
            heading = COMMIT_TYPES.get(kind, heading)
            subject = (
                f"**{markdown(scope)}** \u2013 {markdown(subject)}" if scope else markdown(subject)
            )
        else:
            subject = markdown(subject)
        groups[heading].append(f"- {subject} (`{short}`)")
    for heading, entries in groups.items():
        if entries:
            lines.extend([f"## {heading}", "", *entries, ""])
    lines.extend(
        [
            "## Artifacts",
            "",
            "| Artifact | File | SHA-256 |",
            "| --- | --- | --- |",
            *artifact_rows,
            "",
            "The checksums are also available in `SHA256SUMS.txt`.",
        ]
    )
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (assets / "SHA256SUMS.txt").write_text("\n".join(checksums) + "\n", encoding="ascii")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    write_release_notes(args.assets, args.output, revision=args.commit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
