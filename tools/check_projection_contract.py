"""Validate every command projection's read-only recipe and run the full set."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from kb import fingerprint, project

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
VARIABLE = re.compile(r"\{(VQ_[A-Z0-9_]+)\}")
PLACEHOLDER = re.compile(r"<[^<>]+>")
CommandRecipe = tuple[str, list[str]]


class ContractError(ValueError):
    pass


class _CommandResult(Protocol):
    @property
    def stdout(self) -> bytes: ...

    @property
    def stderr(self) -> bytes: ...

    @property
    def returncode(self) -> int: ...


class _Executor(Protocol):
    def __call__(
        self,
        args: list[str],
        /,
        *,
        cwd: Path,
        capture_output: bool,
    ) -> _CommandResult: ...


class _Fingerprint(Protocol):
    @property
    def value(self) -> str: ...


def _check_matches_producer(producer: list[str], argv: list[str]) -> bool:
    expected = [word for word in producer if word != "--write"]
    actual = [word for word in argv if word != "--check"]
    return (
        argv.count("--check") == 1
        and len(expected) == len(actual)
        and all(
            VARIABLE.fullmatch(right) is not None if PLACEHOLDER.fullmatch(left) else left == right
            for left, right in zip(expected, actual, strict=True)
        )
    )


def _producer_script_error(name: str, producer: list[str], root: Path) -> str | None:
    scripts = [word for word in producer if word.endswith((".py", ".sh"))]
    if len(scripts) != 1:
        return f"{name}: generator must name one repository script"
    script = Path(scripts[0])
    if (
        script.is_absolute()
        or ".." in script.parts
        or not (root / script).is_file()
        or not (root / script).resolve().is_relative_to(root.resolve())
    ):
        return f"{name}: producer script is absent or outside the repository"
    return None


def _validate_entry(entry: object, root: Path) -> tuple[CommandRecipe | None, str | None]:
    if not isinstance(entry, dict) or not isinstance(entry.get("generator"), str):
        return None, "projection entry must declare a generator command"
    if project.rendered(entry):
        return None, None
    name = str(entry.get("path", "<missing path>"))
    raw_argv = entry.get("check")
    argv: list[str] = (
        [str(word) for word in raw_argv if type(word) is str and word]
        if isinstance(raw_argv, list)
        else []
    )
    if not isinstance(raw_argv, list) or not raw_argv or len(argv) != len(raw_argv):
        return None, f"{name}: check must be a nonempty argument array"
    try:
        producer = shlex.split(entry["generator"])
    except (KeyError, TypeError, ValueError):
        return None, f"{name}: invalid generator command"
    if not _check_matches_producer(producer, argv):
        return None, f"{name}: check must use the same producer and arguments with --check"
    script_error = _producer_script_error(name, producer, root)
    return (None, script_error) if script_error is not None else ((name, argv), None)


def commands(root: Path = ROOT, entries: object = None) -> list[CommandRecipe]:
    """Require a checker for every registered command, using its own producer."""
    result: list[CommandRecipe] = []
    failures: list[str] = []
    try:
        loaded = project.load(root) if entries is None else entries
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ContractError(f"{project.PATH}: {error}") from error
    if not isinstance(loaded, list):
        raise ContractError("projection registry must contain an array of tables")
    for entry in loaded:
        recipe, failure = _validate_entry(entry, root)
        if failure is not None:
            failures.append(failure)
        elif recipe is not None:
            result.append(recipe)
    if failures:
        raise ContractError("\n".join(failures))
    return result


def resolved(
    recipes: Sequence[CommandRecipe],
    environment: Mapping[str, str | None],
) -> list[CommandRecipe]:
    """Resolve explicitly supplied source paths; missing inputs stop the run."""
    result: list[CommandRecipe] = []
    for name, argv in recipes:
        values: list[str] = []
        for word in argv:
            resolved_word = word
            match = VARIABLE.fullmatch(word)
            if match:
                key = match[1]
                value = environment.get(key)
                if (
                    value is None
                    or not value
                    or value.startswith("-")
                    or not Path(value).expanduser().is_dir()
                ):
                    raise ContractError(f"{name}: supply {key} as the exact pinned source checkout")
                resolved_word = str(Path(value).expanduser().resolve())
            values.append(resolved_word)
        result.append((name, values))
    return result


def run(
    root: Path = ROOT,
    *,
    environment: Mapping[str, str | None] | None = None,
    execute: _Executor = subprocess.run,
    compute: Callable[[Path], _Fingerprint] = fingerprint.compute,
) -> tuple[bytes, bytes, list[str]]:
    """Run native and command checks outside their individual reader locks."""
    recipes = resolved(commands(root), os.environ if environment is None else environment)
    before = compute(root).value
    outputs: list[bytes] = []
    errors: list[bytes] = []
    failed: list[str] = []
    for name, argv in [("native projections", ["uv", "run", "kb", "project", "--check"]), *recipes]:
        try:
            result = execute(argv, cwd=root, capture_output=True)
        except OSError as error:
            raise ContractError(f"{name}: primary checker cannot start: {error}") from error
        outputs.append(result.stdout)
        errors.append(result.stderr)
        if result.returncode:
            failed.append(f"{name}: exit {result.returncode}")
    if compute(root).value != before:
        raise ContractError("compiler inputs change during projection checks; results are withheld")
    return b"".join(outputs), b"".join(errors), failed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        action="store_true",
        help="execute all registered comparisons; require every source",
    )
    args = parser.parse_args(argv)
    try:
        recipes = commands()
        if not args.run:
            print(f"status=PASS command_projection_contracts={len(recipes)}")
            return 0
        output, errors, failed = run()
    except ContractError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(output)
    sys.stderr.buffer.write(errors)
    if failed:
        print("\n".join(failed), file=sys.stderr)
        return 1
    print(f"status=PASS all_projection_checks command_groups={len(recipes)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
