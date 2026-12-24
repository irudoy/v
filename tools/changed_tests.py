"""Run the fast tests of the subsystems that the changed paths touch.

The changed paths are those that differ from `origin/master` in the commits of
HEAD, in the index and the worktree, and the untracked paths that `.gitignore`
does not exclude. `tools/test-map.toml` maps them to test directories and the
pin-tracer contract, and static import analysis narrows mapped Python edits to
the affected `test_*.py` files within those directories. A path that no
subsystem matches selects the complete fast tier, `make test`. The selection is
printed before it runs.
"""

from __future__ import annotations

import argparse
import ast
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
MAP = ROOT / "tools" / "test-map.toml"
BASE = "origin/master"
RUNTIME_DATA_SUBSYSTEM = "runtime data and owners"


class MapError(Exception):
    """The test map is malformed."""


@dataclass(frozen=True)
class Subsystem:
    name: str
    paths: tuple[str, ...]
    pytest: tuple[str, ...]
    js: bool

    def matches(self, path: str) -> bool:
        return any(glob_pattern(pattern).fullmatch(path) for pattern in self.paths)


@dataclass(frozen=True)
class Selection:
    pytest: tuple[str, ...]
    js: bool
    unmapped: tuple[str, ...]


@cache
def glob_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a path glob: `*` and `?` stay within a segment, `**` spans segments."""
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts))


def load_map(path: Path = MAP) -> tuple[Subsystem, ...]:
    with path.open("rb") as source:
        entries = tomllib.load(source).get("subsystem", [])
    subsystems: list[Subsystem] = []
    names: set[str] = set()
    for entry in entries:
        name = entry.get("name")
        if not isinstance(name, str) or not name or name in names:
            raise MapError(f"{path}: subsystem name {name!r} is missing or repeated")
        names.add(name)
        paths = entry.get("paths", [])
        pytest = entry.get("pytest", [])
        js = entry.get("js", False)
        if not paths or not all(isinstance(item, str) and item for item in paths):
            raise MapError(f"{path}: subsystem {name!r} needs path patterns")
        if not all(isinstance(item, str) and item for item in pytest):
            raise MapError(f"{path}: subsystem {name!r} names an invalid test directory")
        if not isinstance(js, bool) or not (pytest or js):
            raise MapError(f"{path}: subsystem {name!r} selects no tests")
        unknown = set(entry) - {"name", "paths", "pytest", "js"}
        if unknown:
            raise MapError(f"{path}: subsystem {name!r} has unknown keys {sorted(unknown)}")
        subsystems.append(Subsystem(name, tuple(paths), tuple(pytest), js))
    if not subsystems:
        raise MapError(f"{path}: no subsystem is declared")
    return tuple(subsystems)


def _test_directory(path: str) -> str:
    return path.split("/tests/", maxsplit=1)[0] + "/tests"


def _is_test_file(path: str) -> bool:
    if "/tests/" not in path or not path.endswith(".py"):
        return False
    name = Path(path).name
    return name.startswith("test_") or name.endswith("_test.py")


def python_files(root: Path = ROOT) -> frozenset[str]:
    """Tracked and untracked non-ignored Python files under patches/ and tools/."""
    listed = _git(
        root, "ls-files", "--cached", "--others", "--exclude-standard", "patches", "tools"
    )
    return frozenset(path for path in listed if path.endswith(".py") and (root / path).is_file())


def _module_file(dotted: str, known_python: frozenset[str]) -> str | None:
    parts = dotted.split(".")
    base = "/".join(["tools", "kb", "src", *parts] if parts[0] == "kb" else parts)
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if candidate in known_python:
            return candidate
    return None


def _resolve_import_target(
    path: str,
    name: str,
    known_python: frozenset[str],
    by_stem: Mapping[str, Sequence[str]],
) -> str | None:
    target = _module_file(name, known_python)
    if target is None and name and "." not in name and name not in sys.stdlib_module_names:
        beside = str(Path(path).parent / f"{name}.py")
        if beside in known_python:
            return beside
        stems = by_stem.get(name, ())
        if len(stems) == 1:
            return stems[0]
    return target


def _package_inits(target: str, known_python: frozenset[str]) -> set[str]:
    inits: set[str] = set()
    parent = Path(target).parent
    while parent.parts:
        if (init := str(parent / "__init__.py")) in known_python:
            inits.add(init)
        parent = parent.parent
    return inits


def _node_import_names(path: str, node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        if node.level:
            package = Path(path).parents[node.level - 1]
            module = ".".join([*package.parts, *([module] if module else [])])
        return [module, *(f"{module}.{alias.name}" for alias in node.names)]
    return []


@lru_cache(maxsize=2048)
def _scan_file_tokens(
    resolved_path: Path,
    mtime_ns: int,
    size: int,
    rel_path: str,
) -> tuple[frozenset[str], tuple[str, ...]]:
    """Extract `.py` path literals and imported module names from one Python file."""
    del mtime_ns, size
    tree = ast.parse(resolved_path.read_text(encoding="utf-8"))
    path_literals: set[str] = set()
    import_names: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.endswith(".py")
        ):
            path_literals.add(node.value)
        else:
            import_names.extend(_node_import_names(rel_path, node))
    return frozenset(path_literals), tuple(import_names)


def _file_imports(
    path: str,
    known_python: frozenset[str],
    by_stem: Mapping[str, Sequence[str]],
    root: Path = ROOT,
) -> set[str]:
    """Repository Python modules that a file imports or names by its repo path."""
    resolved = (root / path).resolve()
    st = resolved.stat()
    path_literals, import_names = _scan_file_tokens(resolved, st.st_mtime_ns, st.st_size, path)
    found: set[str] = set(path_literals & known_python)
    for name in import_names:
        target = _resolve_import_target(path, name, known_python, by_stem)
        if target is not None:
            found.add(target)
            found.update(_package_inits(target, known_python))
    found.discard(path)
    return found


def build_import_graph(
    paths: Iterable[str],
    root: Path = ROOT,
) -> tuple[dict[str, set[str]], set[str]]:
    """Map each Python file to the repository Python files it directly imports."""
    known = frozenset(paths)
    by_stem: dict[str, list[str]] = defaultdict(list)
    for path in sorted(known):
        by_stem[Path(path).stem].append(path)
    graph: dict[str, set[str]] = {}
    parse_errors: set[str] = set()
    for path in sorted(known):
        try:
            graph[path] = _file_imports(path, known, by_stem, root=root)
        except (OSError, SyntaxError):
            graph[path] = set()
            parse_errors.add(path)
    return graph, parse_errors


def closure(seeds: Iterable[str], graph: Mapping[str, Iterable[str]]) -> set[str]:
    seen = set(seeds)
    stack = list(seeds)
    while stack:
        for other in graph.get(stack.pop(), ()):
            if other not in seen:
                seen.add(other)
                stack.append(other)
    return seen


def _build_reverse_graph(
    py_files: frozenset[str],
    root: Path,
) -> tuple[dict[str, set[str]], set[str]]:
    graph, parse_errors = build_import_graph(py_files, root=root)
    reverse: dict[str, set[str]] = defaultdict(set)
    for importer, imported in graph.items():
        for target in imported:
            reverse[target].add(importer)
    for test_file in py_files:
        if not _is_test_file(test_file):
            continue
        for parent in Path(test_file).parents:
            conftest = str(parent / "conftest.py")
            if conftest in py_files:
                reverse[conftest].add(test_file)
    return reverse, parse_errors


def narrow_pytest_targets(
    paths: Iterable[str],
    selection: Selection,
    subsystems: Sequence[Subsystem],
    root: Path = ROOT,
) -> tuple[str, ...]:
    """Narrow subsystem pytest directories to affected test_*.py files for Python edits."""
    if selection.unmapped or not selection.pytest:
        return selection.pytest
    py_files = python_files(root)
    reverse, parse_errors = _build_reverse_graph(py_files, root)

    selected_dirs: set[str] = set()
    selected_files: set[str] = set()
    for path in paths:
        matched = [subsystem for subsystem in subsystems if subsystem.matches(path)]
        dirs = {directory for subsystem in matched for directory in subsystem.pytest}
        if not dirs:
            continue
        is_runtime_data = any(subsystem.name == RUNTIME_DATA_SUBSYSTEM for subsystem in matched)
        if (
            is_runtime_data
            or not path.endswith(".py")
            or path not in py_files
            or path in parse_errors
        ):
            selected_dirs.update(dirs)
            continue
        reached = closure({path}, reverse)
        hit_tests = {
            candidate
            for candidate in reached
            if _is_test_file(candidate) and _test_directory(candidate) in dirs
        }
        if _is_test_file(path) and _test_directory(path) in dirs:
            hit_tests.add(path)
        if hit_tests:
            selected_files.update(hit_tests)
        else:
            selected_dirs.update(dirs)

    narrowed_files = {path for path in selected_files if _test_directory(path) not in selected_dirs}
    return tuple(sorted(selected_dirs | narrowed_files))


def select(paths: Iterable[str], subsystems: Sequence[Subsystem]) -> Selection:
    pytest: set[str] = set()
    js = False
    unmapped: list[str] = []
    for path in paths:
        matched = [subsystem for subsystem in subsystems if subsystem.matches(path)]
        if not matched:
            unmapped.append(path)
        for subsystem in matched:
            pytest.update(subsystem.pytest)
            js = js or subsystem.js
    return Selection(tuple(sorted(pytest)), js, tuple(unmapped))


def _git(root: Path, *arguments: str) -> list[str]:
    git_bin = shutil.which("git") or "git"
    result = subprocess.run(  # noqa: S603
        [git_bin, *arguments], cwd=root, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise MapError(f"git {' '.join(arguments)} failed: {result.stderr.strip()}")
    return result.stdout.splitlines()


def changed_paths(base: str = BASE, root: Path = ROOT) -> tuple[str, ...]:
    _git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    paths = set(_git(root, "diff", "--name-only", f"{base}...HEAD"))
    paths.update(_git(root, "diff", "--name-only", "HEAD"))
    paths.update(_git(root, "ls-files", "--others", "--exclude-standard"))
    return tuple(sorted(path for path in paths if path))


def _pytest_command(pytest_bin: str, targets: Sequence[str]) -> list[str]:
    use_xdist = len(targets) > 2 or any(not target.endswith(".py") for target in targets)
    xdist_args = ("-n", "auto", "--dist", "loadgroup") if use_xdist else ()
    return [
        *shlex.split(pytest_bin),
        "-q",
        *xdist_args,
        "-m",
        "not slow and not hardware_record",
        *targets,
    ]


def _execute_selection(
    args: argparse.Namespace,
    selection: Selection,
    targets: Sequence[str],
) -> int:
    if selection.unmapped:
        for path in selection.unmapped:
            print(f"test-changed: unmapped path {path}")
        print("test-changed: running make test")
        if args.dry_run:
            return 0
        return subprocess.call([*shlex.split(args.make), "test"], cwd=ROOT)  # noqa: S603
    for target in targets:
        print(f"test-changed: pytest {target}")
    if selection.js:
        print("test-changed: pin-tracer contract")
    if args.dry_run:
        return 0
    status = 0
    if targets:
        status = subprocess.call(_pytest_command(args.pytest, targets), cwd=ROOT)  # noqa: S603
    if selection.js:
        status = (
            subprocess.call(  # noqa: S603
                [*shlex.split(args.npm), "--prefix", "tools/pin-tracer", "test"], cwd=ROOT
            )
            or status
        )
    return status


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE, help="commit the changes are measured against")
    parser.add_argument("--pytest", default="uv run pytest", help="pytest command")
    parser.add_argument("--npm", default="npm", help="npm command")
    parser.add_argument("--make", default="make", help="make command for the fallback")
    parser.add_argument("--dry-run", action="store_true", help="print the selection only")
    args = parser.parse_args(argv)
    try:
        paths = changed_paths(args.base)
        subsystems = load_map()
        selection = select(paths, subsystems)
        targets = narrow_pytest_targets(paths, selection, subsystems)
    except (OSError, MapError, tomllib.TOMLDecodeError) as error:
        print(f"test-changed: {error}", file=sys.stderr)
        return 2
    print(f"test-changed: {len(paths)} paths differ from {args.base}")
    if not paths:
        return 0
    return _execute_selection(args, selection, targets)


if __name__ == "__main__":
    raise SystemExit(main())
