"""Generate and check declared repository projections and knowledge access rules."""

from __future__ import annotations

import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import repo
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from types import ModuleType

PATH = Path("tools/kb/projections.toml")
HOOK = Path("tools/kb/hook.py")
KEYS = {"path", "generator", "inputs", "consumers", "read", "check"}
REQUIRED = KEYS - {"check"}
READ = ("guarded", "open")
# A tracked file whose first lines say this declares itself generated.
GENERATED = re.compile(r"(?i)generated (?:by|from)|do not edit|not survive the next run")
HEAD_LINES = 6
_PYTHON_NO_ARG_FLAGS = frozenset("BEIOPqsuSv")
_WORKSPACE_SRC_ROOTS = (
    Path("tools/romcore/src"),
    Path("tools/kb/src"),
)


def _is_python_command(word: str) -> bool:
    stem = Path(word).name
    return stem == "python" or stem.startswith("python3")


def _is_python_flag(word: str) -> bool:
    return (
        len(word) >= 2
        and word.startswith("-")
        and not word.startswith("--")
        and all(ch in _PYTHON_NO_ARG_FLAGS for ch in word[1:])
    )


def _resolve_script_path(script_text: str, root: Path) -> Path | None:
    script = Path(script_text)
    if script.is_absolute() or ".." in script.parts:
        return None
    candidate = root / script
    if not candidate.is_file() or not candidate.resolve().is_relative_to(root.resolve()):
        return None
    return candidate


def _resolve_module_path(module: str, root: Path, *, via_uv: bool) -> Path | None:
    parts = module.split(".")
    if not module or any(not part.isidentifier() for part in parts):
        return None
    resolved_root = root.resolve()
    source_roots = (root, *(root / rel for rel in _WORKSPACE_SRC_ROOTS)) if via_uv else (root,)
    for base in source_roots:
        for candidate in (
            base.joinpath(*parts[:-1], f"{parts[-1]}.py"),
            base.joinpath(*parts, "__main__.py"),
        ):
            if candidate.is_file() and candidate.resolve().is_relative_to(resolved_root):
                return candidate
    return None


_INVALID_PRODUCER = "generator must name one repository script or python -m module"


def _validate_python_producer(
    producer: Sequence[str],
    index: int,
    root: Path,
    *,
    via_uv: bool,
) -> tuple[int, tuple[str, str] | None]:
    while index < len(producer) and _is_python_flag(producer[index]):
        index += 1
    if index >= len(producer):
        return index, ("", _INVALID_PRODUCER)
    if producer[index] == "-m":
        if index + 1 >= len(producer):
            return index + 1, ("", _INVALID_PRODUCER)
        module = producer[index + 1]
        problem = (
            None
            if _resolve_module_path(module, root, via_uv=via_uv) is not None
            else (module, f"producer module {module!r} is absent or outside the repository")
        )
        return index + 2, problem
    script = producer[index]
    if not script.endswith(".py"):
        return index + 1, ("", _INVALID_PRODUCER)
    problem = (
        None
        if _resolve_script_path(script, root) is not None
        else (script, "producer script is absent or outside the repository")
    )
    return index + 1, problem


def validate_command_producer(
    producer: Sequence[str],
    root: Path,
) -> tuple[int, tuple[str, str] | None]:
    """Validate a command projection's producer target left-to-right.

    Returns ``(arg_start, error)`` where ``arg_start`` indexes the first
    generator argument after the producer target and ``error`` is
    ``(target, reason)`` on failure or ``None`` when valid.
    """
    via_uv = len(producer) >= 2 and producer[0] == "uv" and producer[1] == "run"
    index = 2 if via_uv else 0
    if index >= len(producer):
        return index, ("", _INVALID_PRODUCER)
    if _is_python_command(producer[index]):
        return _validate_python_producer(producer, index + 1, root, via_uv=via_uv)
    script = producer[index]
    if via_uv or not script.endswith((".py", ".sh")):
        return index + 1, ("", _INVALID_PRODUCER)
    problem = (
        None
        if _resolve_script_path(script, root) is not None
        else (script, "producer script is absent or outside the repository")
    )
    return index + 1, problem


def load(root: Path = repo.ROOT) -> list[dict[str, Any]]:
    raw = tomllib.loads((root / PATH).read_text(encoding="utf-8")).get("projection", [])
    return list(raw)


def _hook() -> ModuleType:
    """The access guard of this working tree."""
    found = importlib.util.spec_from_file_location(
        "kb_hook", Path(__file__).resolve().parents[2] / HOOK.name
    )
    assert found is not None  # noqa: S101
    assert found.loader is not None  # noqa: S101
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    return module


hook = _hook()
split, matches, markers = hook.split, hook.matches, hook.markers


def tracked(root: Path = repo.ROOT) -> list[str]:
    git = shutil.which("git") or "git"
    result = subprocess.run(  # noqa: S603
        [git, "ls-files", "-z"], cwd=root, capture_output=True, check=True
    )
    return sorted(name for name in result.stdout.decode().split("\0") if name)


def section_span(text: str, name: str) -> tuple[int, int] | None:
    """(start, stop) of the text between the markers of a section, or None."""
    begin, end = markers(name)
    start, stop = text.find(begin), text.find(end)
    if start < 0 or stop < start:
        return None
    return start + len(begin), stop


def rendered(entry: Mapping[str, Any]) -> bool:
    """Whether `kb` renders the projection."""
    return str(entry.get("generator", "")).startswith("kb.")


def generator(entry: Mapping[str, Any]) -> Callable[[Path], Any]:
    module, _, function = str(entry["generator"]).partition(":")
    fn: Callable[[Path], Any] = getattr(import_module(module), function)
    return fn


def renderings(root: Path, entry: Mapping[str, Any]) -> dict[str, str]:
    """{file: text} of a projection that `kb` renders as whole files."""
    result = generator(entry)(root)
    if isinstance(result, dict):
        return {Path(name).as_posix(): str(text) for name, text in result.items()}
    return {str(split(entry["path"])[0]): str(result)}


def current(root: Path, entry: Mapping[str, Any]) -> str | None:
    """The current content of a projection that `kb` renders."""
    file, section = split(entry["path"])
    text = (root / str(file)).read_bytes().decode("utf-8")
    if section is None:
        return text
    span = section_span(text, section)
    return None if span is None else text[span[0] : span[1]]


def write(
    root: Path = repo.ROOT,
    paths: Iterable[str] = (),
    check: bool = False,  # noqa: FBT001, FBT002
) -> list[tuple[str, bool]]:
    """Render the projections of `kb`, or those of
    `paths`; return [(path, changed)]. With `check`, write nothing and
    return whether each file differs from its rendering."""
    entries = [entry for entry in load(root) if rendered(entry)]
    selected = set(paths)
    unknown = sorted(selected - {entry["path"] for entry in entries})
    if unknown:
        raise KbError(f"no projection that kb renders: {', '.join(unknown)}", code=2)
    done: list[tuple[str, bool]] = []
    for entry in entries:
        if selected and entry["path"] not in selected:
            continue
        file, section = split(entry["path"])
        if section is None:
            changed = False
            for name, text in sorted(renderings(root, entry).items()):
                path = root / name
                if not path.is_file() or path.read_bytes() != text.encode("utf-8"):
                    if not check:
                        _replace(path, text)
                    changed = True
            done.append((entry["path"], changed))
            continue
        old = (root / file).read_bytes().decode("utf-8")
        span = section_span(old, section)
        if span is None:
            raise KbError(f"{file} has no markers {' '.join(markers(section))}", code=1)
        new = old[: span[0]] + generator(entry)(root) + old[span[1] :]
        if new != old and not check:
            _replace(root / file, new)
        done.append((entry["path"], new != old))
    return done


def _replace(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temp_path = Path(temporary)
    with os.fdopen(handle, "w", encoding="utf-8", newline="") as target:
        target.write(text)
    temp_path.chmod(mode)
    temp_path.replace(path)


def _paths(root: Path, items: Iterable[str], files: list[str]) -> list[str]:
    """Repository paths among `items` (entries with a slash) that match no
    tracked file or directory."""
    missing: list[str] = []
    for item in items:
        if "/" not in item:
            continue
        pattern = item.rstrip("/")
        if (
            any(matches(pattern, name) or name.startswith(pattern + "/") for name in files)
            or (root / pattern).exists()
        ):
            continue
        missing.append(item)
    return missing


def _compare(root: Path, entry: Mapping[str, Any], found: list[str]) -> list[str]:
    """Failure lines of the files of a projection that `kb` renders whole,
    whose tracked files are `found`."""
    fix = f"(fix: uv run kb project {shlex.quote(entry['path'])})"
    files = renderings(root, entry)
    failures = [
        f"{name}: matches {entry['path']} and is no file of its rendering "
        f"(fix: git rm {shlex.quote(name)})"
        for name in sorted(set(found) - set(files))
    ]
    for name, text in sorted(files.items()):
        if not matches(split(entry["path"])[0], name):
            failures.append(
                f"{name}: lies outside the path of projection {entry['path']} "
                f"(fix: {entry['generator']})"
            )
        elif not (root / name).is_file():
            failures.append(f"{name}: missing {fix}")
        elif name not in found:
            failures.append(f"{name}: not tracked (fix: git add {shlex.quote(name)})")
        elif (root / name).read_bytes() != text.encode("utf-8"):
            failures.append(f"{name}: file: differs from its rendering {fix}")
    return failures


def _check_rendered_entry(  # noqa: PLR0913, PLR0917
    root: Path,
    entry: Mapping[str, Any],
    where: str,
    fix: str,
    file: str,
    section: str | None,
    found: list[str],
) -> list[str]:
    try:
        render = generator(entry)
    except (ImportError, AttributeError, ValueError):
        return [f"{where}: generator {entry['generator']} is no function of kb {fix}"]
    if not found:
        return []
    if section is None:
        return _compare(root, entry, found)
    text = current(root, entry)
    if text is None:
        return [
            (
                f"{file}: {section}: no markers {' '.join(markers(section))} "
                f"(fix: add them and run uv run kb project {shlex.quote(entry['path'])})"
            )
        ]
    if text != render(root):
        return [
            (
                f"{file}: {section or 'file'}: differs from its rendering "
                f"(fix: uv run kb project {shlex.quote(entry['path'])})"
            )
        ]
    return []


def _check_command_entry(
    root: Path,
    entry: Mapping[str, Any],
    where: str,
    fix: str,
    files: list[str],
) -> list[str]:
    try:
        producer = shlex.split(str(entry["generator"]))
    except ValueError:
        return [f"{where}: invalid generator command {fix}"]
    failures: list[str] = []
    arg_start, problem = validate_command_producer(producer, root)
    if problem is not None:
        target, reason = problem
        detail = f"generator names {target}, which does not exist" if target else reason
        failures.append(f"{where}: {detail} {fix}")
    words = [word for word in producer[arg_start:] if "/" in word and not word.startswith("-")]
    failures.extend(
        f"{where}: generator names {item}, which does not exist {fix}"
        for item in _paths(root, words, files)
    )
    return failures


def _check_entry(  # noqa: PLR0913, PLR0917
    root: Path,
    index: int,
    entry: Mapping[str, Any],
    files: list[str],
    owners: dict[str, str],
    fix: str,
) -> list[str]:
    failures: list[str] = []
    where = f"{PATH.as_posix()}: projection {entry.get('path', index)}"
    if set(entry) - KEYS or REQUIRED - set(entry):
        return [
            (
                f"{where}: keys {sorted(set(entry) - KEYS)} unknown, "
                f"{sorted(REQUIRED - set(entry))} missing {fix}"
            )
        ]
    if entry["read"] not in READ:
        failures.append(f"{where}: read {entry['read']!r} is none of {', '.join(READ)} {fix}")
    file, section = split(entry["path"])
    found = [name for name in files if matches(file, name)]
    if not found:
        failures.append(f"{where}: path matches no tracked file {fix}")
    for name in found:
        if name in owners:
            failures.append(f"{where}: {name} is also a file of projection {owners[name]} {fix}")
        owners[name] = entry["path"]
    for key in ("inputs", "consumers"):
        failures.extend(
            f"{where}: {key} {item} does not exist {fix}"
            for item in _paths(root, entry[key], files)
        )
    if rendered(entry):
        failures.extend(_check_rendered_entry(root, entry, where, fix, file, section, found))
    else:
        failures.extend(_check_command_entry(root, entry, where, fix, files))
    return failures


def _check_unregistered_generated(
    root: Path,
    files: list[str],
    owners: dict[str, str],
    fix: str,
) -> list[str]:
    failures: list[str] = []
    trees = tuple(repo.config(root).get("guard", {}).get("trees", ()))
    for name in files:
        if (
            name in owners
            or name.startswith(trees)
            or not (root / name).is_file()
            or (root / name).is_symlink()
        ):
            continue
        try:
            with (root / name).open(encoding="utf-8") as source:
                head = "".join(source.readline() for _ in range(HEAD_LINES))
        except (UnicodeDecodeError, OSError):
            continue
        if GENERATED.search(head):
            failures.append(
                f"{name}: declares itself generated and no projection registers it {fix}"
            )
    return failures


def check(root: Path = repo.ROOT) -> list[str]:
    """Failure lines of the `projections` check."""
    failures: list[str] = []
    fix = f"(fix: edit {PATH.as_posix()})"
    files = tracked(root)
    owners: dict[str, str] = {}
    try:
        entries = load(root)
    except (OSError, tomllib.TOMLDecodeError) as error:
        return [f"{PATH.as_posix()}: {error}"]
    for index, entry in enumerate(entries):
        failures.extend(_check_entry(root, index, entry, files, owners, fix))
    failures.extend(_check_unregistered_generated(root, files, owners, fix))
    return failures


# Generators ------------------------------------------------------------------


def agents(root: Path = repo.ROOT) -> str:
    """The `kb` section of AGENTS.md: concise knowledge access rules and core commands."""
    _ = root
    lines = [
        "",
        "",
        "## Knowledge access",
        "",
        "Generated by `uv run kb project AGENTS.md#kb`.",
        "",
        "- Start with `uv run kb brief` for graph state, layouts, fact owners,",
        "  and open gaps. `uv run kb` (and the `kb` MCP server) answers queries",
        "  over symbols, meanings, links, statuses, and evidence across every",
        "  layout. Ask `kb` before searching registries or reading `l0/`.",
        "- `tools/kb/hook.py` denies reading, searching, and editing `kb/` and",
        "  `l0/`, reading guarded projections, and editing generated files listed",
        "  in `tools/kb/projections.toml`. `uv run kb guard off --session <id>`",
        "  disables it for maintenance (`on` re-enables; `status` inspects).",
        "- Edit facts in their owning source (`uv run kb brief` or",
        "  `tools/kb/contracts.toml`) and regenerate projections with",
        "  `uv run kb project`.",
        "",
        "| Task | Command |",
        "|---|---|",
        "| Graph state, layouts, owners, and open gaps | `uv run kb brief` |",
        "| Search entities by keywords | `uv run kb find <words>` |",
        (
            "| Inspect an entity, symbol, or layout address | "
            "`uv run kb show <ref>` / `uv run kb at <layout>:<addr>` |"
        ),
        (
            "| Trace a meaning across layouts, impact, or paths | "
            "`uv run kb where <ref>` / `uv run kb impact <ref>` / `uv run kb path <a> <b>` |"
        ),
        (
            "| Check feature gaps, candidates, or function code | "
            "`uv run kb gaps` / `uv run kb suggest <ref> --layout <l>` / `uv run kb code <ref>` |"
        ),
        "",
    ]
    return "\n".join(lines) + "\n"


def ignore(root: Path = repo.ROOT) -> str:
    """The ripgrep `.ignore` file: guarded trees and guarded projections."""
    guard = hook.Guard(root)
    lines = [
        "# Generated by `uv run kb project .ignore` from `tools/kb/config.toml` and",
        "# `tools/kb/projections.toml`. Do not edit.",
        "# ripgrep-based search skips the knowledge files, L0 exports, and guarded",
        "# projections; `kb` commands answer queries over them.",
    ]
    entries = [f"/{tree}/" for tree in guard.trees]
    entries += [
        f"/{option}"
        for entry in guard.projections
        if entry.get("read") == "guarded"
        for option in hook.expand(split(entry["path"])[0])
    ]
    lines.extend(dict.fromkeys(entries))
    return "\n".join(lines) + "\n"
