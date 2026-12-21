"""Check execution image tags against the simulator version pin."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IMAGE_SCRIPTS = (
    "tools/sh-elf-run/run.sh",
    "tools/sh-elf-run/run-npkern.sh",
    "tools/sh-elf-run/generate-targets.sh",
)


class VersionError(Exception):
    """Machine configuration and the executable consumer disagree."""


def _text(path: str | Path) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _single(path: str | Path, pattern: str) -> str:
    """Read the one capture a pinning file is required to carry."""
    found = [str(match.group(1)) for match in re.finditer(pattern, _text(path), re.MULTILINE)]
    if len(found) != 1:
        raise VersionError(
            f"{path} carries {len(found)} pins matching {pattern!r}, exactly one is required"
        )
    return found[0]


def simulator_version() -> str:
    """Read the GDB SH simulator version the execution gate demands."""
    return _single(
        "tools/sh-elf-run/verify_map_switching.py",
        r'^EXPECTED_SIMULATOR_VERSION = "(\S+)"$',
    )


def python_version() -> str:
    return _single("pyproject.toml", r'^requires-python = ">=(\d+\.\d+),')


def check_execution_image() -> None:
    """Require the execution image tag to name the simulator the gate demands."""
    expected = simulator_version()
    for path in IMAGE_SCRIPTS:
        tag = _single(path, r"^image_name=\$\{VQ_SH_ELF_IMAGE:-vq-sh-elf-run:(\S+)\}$")
        if tag != expected:
            raise VersionError(
                f"{path} runs vq-sh-elf-run:{tag}, the gate requires the "
                f"GDB SH simulator {expected}"
            )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate execution image tags against the simulator version",
    )
    parser.parse_args(argv)
    try:
        check_execution_image()
    except VersionError as error:
        print(f"version index: {error}", file=sys.stderr)
        return 1
    print("version pins: execution image tags match the simulator")
    return 0


if __name__ == "__main__":
    sys.exit(main())
