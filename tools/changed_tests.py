#!/usr/bin/env python3
"""Run the fast tests of the subsystems that the changed paths touch.

The changed paths are those that differ from `origin/master` in the commits of
HEAD, in the index and the worktree, and the untracked paths that `.gitignore`
does not exclude. `tools/test-map.toml` maps them to test directories and the
pin-tracer contract, and static import analysis narrows mapped Python edits to
the affected `test_*.py` files within those directories. A path that no
subsystem matches selects the complete fast tier, `make test`. The selection is
printed before it runs.
"""

import argparse
import ast
import re
import shlex
import subprocess
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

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

    def matches(self, path):
        return any(glob_pattern(pattern).fullmatch(path) for pattern in self.paths)


@dataclass(frozen=True)
class Selection:
    pytest: tuple[str, ...]
    js: bool
    unmapped: tuple[str, ...]


def glob_pattern(pattern):
    """Compile a path glob: `*` and `?` stay within a segment, `**` spans segments."""
    parts = []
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


def load_map(path=MAP):
    with path.open("rb") as source:
        entries = tomllib.load(source).get("subsystem", [])
    subsystems = []
    names = set()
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


def _test_directory(path):
    return path.split("/tests/")[0] + "/tests"


def _is_test_file(path):
    if "/tests/" not in path or not path.endswith(".py"):
        return False
    name = Path(path).name
    return name.startswith("test_") or name.endswith("_test.py")


def python_files(root=ROOT):
    """Tracked and untracked non-ignored Python files under patches/ and tools/."""
    listed = _git(
        root, "ls-files", "--cached", "--others", "--exclude-standard", "patches", "tools"
    )
    return frozenset(path for path in listed if path.endswith(".py") and (root / path).is_file())


def _module_file(dotted, known_python):
    parts = dotted.split(".")
    base = "/".join(["tools", "kb", "src", *parts] if parts[0] == "kb" else parts)
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if candidate in known_python:
            return candidate
    return None


def _file_imports(path, known_python, by_stem, root=ROOT):
    """Repository Python modules that a file imports or names by its repo path."""
    tree = ast.parse((root / path).read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                package = Path(path).parents[node.level - 1]
                module = ".".join([*package.parts, *([module] if module else [])])
            names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in known_python
        ):
            found.add(node.value)
        for name in names:
            target = _module_file(name, known_python)
            if target is None and name and "." not in name and name not in sys.stdlib_module_names:
                beside = str(Path(path).parent / f"{name}.py")
                if beside in known_python:
                    target = beside
                elif len(by_stem.get(name, ())) == 1:
                    (target,) = by_stem[name]
            if target:
                found.add(target)
                parent = Path(target).parent
                while parent.parts:
                    if (init := str(parent / "__init__.py")) in known_python:
                        found.add(init)
                    parent = parent.parent
    found.discard(path)
    return found


def build_import_graph(paths, root=ROOT):
    """Map each Python file to the repository Python files it directly imports."""
    known = frozenset(paths)
    by_stem = defaultdict(list)
    for path in sorted(known):
        by_stem[Path(path).stem].append(path)
    graph = {}
    parse_errors = set()
    for path in sorted(known):
        try:
            graph[path] = _file_imports(path, known, by_stem, root=root)
        except (OSError, SyntaxError):
            graph[path] = set()
            parse_errors.add(path)
    return graph, parse_errors


def closure(seeds, graph):
    seen = set(seeds)
    stack = list(seeds)
    while stack:
        for other in graph.get(stack.pop(), ()):
            if other not in seen:
                seen.add(other)
                stack.append(other)
    return seen


def narrow_pytest_targets(paths, selection, subsystems, root=ROOT):
    """Narrow subsystem pytest directories to affected test_*.py files for Python edits."""
    if selection.unmapped or not selection.pytest:
        return selection.pytest
    py_files = python_files(root)
    graph, parse_errors = build_import_graph(py_files, root=root)
    reverse = defaultdict(set)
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

    selected_dirs = set()
    selected_files = set()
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


def select(paths, subsystems):
    pytest = set()
    js = False
    unmapped = []
    for path in paths:
        matched = [subsystem for subsystem in subsystems if subsystem.matches(path)]
        if not matched:
            unmapped.append(path)
        for subsystem in matched:
            pytest.update(subsystem.pytest)
            js = js or subsystem.js
    return Selection(tuple(sorted(pytest)), js, tuple(unmapped))


def _git(root, *arguments):
    result = subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise MapError(f"git {' '.join(arguments)} failed: {result.stderr.strip()}")
    return result.stdout.splitlines()


def changed_paths(base=BASE, root=ROOT):
    _git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    paths = set(_git(root, "diff", "--name-only", f"{base}...HEAD"))
    paths.update(_git(root, "diff", "--name-only", "HEAD"))
    paths.update(_git(root, "ls-files", "--others", "--exclude-standard"))
    return tuple(sorted(path for path in paths if path))


def _pytest_command(pytest_bin, targets):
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


def main(argv=None):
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
    if selection.unmapped:
        for path in selection.unmapped:
            print(f"test-changed: unmapped path {path}")
        print("test-changed: running make test")
        if args.dry_run:
            return 0
        return subprocess.call([*shlex.split(args.make), "test"], cwd=ROOT)
    for target in targets:
        print(f"test-changed: pytest {target}")
    if selection.js:
        print("test-changed: pin-tracer contract")
    if args.dry_run:
        return 0
    status = 0
    if targets:
        status = subprocess.call(_pytest_command(args.pytest, targets), cwd=ROOT)
    if selection.js:
        status = (
            subprocess.call(
                [*shlex.split(args.npm), "--prefix", "tools/pin-tracer", "test"], cwd=ROOT
            )
            or status
        )
    return status


if __name__ == "__main__":
    raise SystemExit(main())
