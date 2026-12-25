"""Enforce layered package boundaries and acyclicity via stdlib AST inspection."""

from __future__ import annotations

import ast
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]

# Directed package allowlist across the 9 architectural layers.
# Layer 0 (primitives/wire codecs): romcore, tools.protocols
# Self-contained flasher backend:   tools.hitachi_flasher
# Layer 1 (knowledge/diagnostics):  kb, tools.diagnostics
# Layer 2 (firmware builders):      patches
# Layer 3 (downstream tools/UI):    tools.logs, tools.mapkit, tools.nulz_vq_plugin
ALLOWED_DEPENDENCIES: Mapping[str, frozenset[str]] = {
    "romcore": frozenset(),
    "tools.protocols": frozenset(),
    "tools.hitachi_flasher": frozenset(),
    "kb": frozenset({"romcore"}),
    "tools.diagnostics": frozenset({"romcore", "tools.protocols", "kb"}),
    "patches": frozenset({"romcore", "tools.protocols"}),
    "tools.logs": frozenset({"romcore", "tools.protocols"}),
    "tools.mapkit": frozenset({"romcore", "tools.protocols", "kb", "patches"}),
    "tools.nulz_vq_plugin": frozenset({"romcore", "tools.protocols", "tools.hitachi_flasher"}),
}

PACKAGE_DIRS: tuple[tuple[str, str], ...] = (
    ("tools/romcore/src/romcore", "romcore"),
    ("tools/protocols", "tools.protocols"),
    ("tools/hitachi_flasher", "tools.hitachi_flasher"),
    ("tools/kb/src/kb", "kb"),
    ("tools/diagnostics", "tools.diagnostics"),
    ("patches", "patches"),
    ("tools/logs", "tools.logs"),
    ("tools/mapkit", "tools.mapkit"),
    ("tools/nulz_vq_plugin", "tools.nulz_vq_plugin"),
)

BUNDLED_PROTOCOL_FILES: tuple[str, ...] = (
    "tools/protocols/__init__.py",
    "tools/protocols/crc16.py",
    "tools/protocols/live_tuning_protocol.py",
)

_PATCHES_PATH_RE = re.compile(r"(?:^|[\"'`(\s])patches/")
_PLUGIN_PATH_LITERAL_RE = re.compile(r'Path\(["\']patches["\']\)')


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    kind: str
    message: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"{loc}: [{self.kind}] {self.message}"


_ROOT_LAYER_MAP: Mapping[str, str] = {
    "romcore": "romcore",
    "kb": "kb",
    "patches": "patches",
}
_TOOLS_SUBPACKAGE_ALIASES: Mapping[str, str] = {
    "romcore": "romcore",
    "kb": "kb",
}


_ZERO_TOOLS_LAYERS: frozenset[str] = frozenset(
    {
        "romcore",
        "tools.protocols",
        "tools.hitachi_flasher",
    }
)


def _classify_target(module: str) -> str | None:
    """Map an imported module name to one of the 9 scoped architectural layers."""
    if not module:
        return None
    parts = module.split(".")
    root = parts[0]
    if root in _ROOT_LAYER_MAP:
        return _ROOT_LAYER_MAP[root]
    if root == "tools" and len(parts) >= 2:
        sub = parts[1]
        if sub in _TOOLS_SUBPACKAGE_ALIASES:
            return _TOOLS_SUBPACKAGE_ALIASES[sub]
        candidate = f"tools.{sub}"
        if candidate in ALLOWED_DEPENDENCIES:
            return candidate
    return None


def _file_package_parts(root: Path, rel_dir: str, source_pkg: str, path: Path) -> tuple[str, ...]:
    rel_inside = path.relative_to(root / rel_dir).with_suffix("")
    return tuple(source_pkg.split(".")) + rel_inside.parts[:-1]


def _resolve_relative_import(
    pkg_parts: Sequence[str],
    level: int,
    module: str | None,
) -> str:
    keep = len(pkg_parts) - level + 1
    up = list(pkg_parts[:keep]) if keep > 0 else []
    if module is not None and module:
        up.extend(module.split("."))
    return ".".join(up)


def _import_from_modules(node: ast.ImportFrom, pkg_parts: Sequence[str]) -> list[str]:
    if node.level == 0:
        if node.module is None or not node.module:
            return []
        base = node.module
    else:
        base = _resolve_relative_import(pkg_parts, node.level, node.module)
        if not base:
            return [alias.name for alias in node.names if alias.name != "*"]
    return [base, *(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")]


def _iter_imports(
    tree: ast.AST,
    pkg_parts: Sequence[str] = (),
) -> Iterable[tuple[int, str]]:
    """Yield ``(lineno, full_module_name)`` for absolute and resolved relative imports."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            for mod in _import_from_modules(node, pkg_parts):
                yield node.lineno, mod


def _iter_scoped_python_files(root: Path, rel_dir: str) -> list[Path]:
    base = root / rel_dir
    if not base.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(base.rglob("*.py")):
        rel_parts = path.relative_to(base).parts
        if "__pycache__" in rel_parts or "tests" in rel_parts:
            continue
        files.append(path)
    return files


def _find_cycles(edges: Mapping[str, set[str]]) -> list[list[str]]:
    """Return sorted elementary package cycles via DFS."""
    cycles: list[list[str]] = []
    seen_canonical: set[tuple[str, ...]] = set()
    nodes = sorted(edges)

    def dfs(start: str, current: str, path: list[str], visited: set[str]) -> None:
        for nxt in sorted(edges.get(current, ())):
            if nxt == start:
                ring = tuple(path)
                min_idx = min(range(len(ring)), key=ring.__getitem__)
                canonical = ring[min_idx:] + ring[:min_idx]
                if canonical not in seen_canonical:
                    seen_canonical.add(canonical)
                    cycles.append([*canonical, canonical[0]])
            elif nxt not in visited and nxt >= start:
                visited.add(nxt)
                path.append(nxt)
                dfs(start, nxt, path, visited)
                path.pop()
                visited.remove(nxt)

    for node in nodes:
        dfs(node, node, [node], {node})
    return cycles


def _check_kb_tools_ban(rel_path: str, tree: ast.AST) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            violations.extend(
                Violation(
                    rel_path,
                    node.lineno,
                    "kb-tools-ban",
                    f"kb package must not import {alias.name!r}",
                )
                for alias in node.names
                if alias.name == "tools" or alias.name.startswith("tools.")
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module is not None
            and (node.module == "tools" or node.module.startswith("tools."))
        ):
            violations.append(
                Violation(
                    rel_path,
                    node.lineno,
                    "kb-tools-ban",
                    f"kb package must not import from {node.module!r}",
                )
            )
    return violations


def _check_bundled_file(
    root: Path,
    path: Path,
    rel_dir: str,
    bundle_pkg: str,
) -> list[Violation]:
    rel_path = path.relative_to(root).as_posix()
    rel_inside = path.relative_to(root / rel_dir).with_suffix("")
    pkg_parts = _file_package_parts(root, rel_dir, bundle_pkg, path)
    max_rel_level = len(rel_inside.parts)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > max_rel_level:
            resolved = _resolve_relative_import(pkg_parts, node.level, node.module)
            violations.append(
                Violation(
                    rel_path,
                    node.lineno,
                    "bundle-self-contained",
                    f"bundled module must not use relative import escaping {bundle_pkg} "
                    f"(resolved {resolved or node.module!r})",
                )
            )
    for lineno, mod in _iter_imports(tree, pkg_parts):
        if mod == bundle_pkg or mod.startswith(f"{bundle_pkg}."):
            # Relative intra-bundle imports are allowed; absolute tools.<bundle> fails below.
            continue
        if mod == "tools" or mod.startswith("tools."):
            violations.append(
                Violation(
                    rel_path,
                    lineno,
                    "bundle-self-contained",
                    f"bundled module must not import external {mod!r}",
                )
            )
    for lineno, mod in _iter_imports(tree):
        if mod == "tools" or mod.startswith("tools."):
            violations.append(
                Violation(
                    rel_path,
                    lineno,
                    "bundle-self-contained",
                    f"bundled module must use relative imports instead of {mod!r}",
                )
            )
    return violations


def _check_bundled_self_containment(root: Path) -> list[Violation]:
    targets: list[tuple[Path, str, str]] = [
        (path, "tools/hitachi_flasher", "tools.hitachi_flasher")
        for path in _iter_scoped_python_files(root, "tools/hitachi_flasher")
    ]
    for rel in BUNDLED_PROTOCOL_FILES:
        path = root / rel
        if path.is_file():
            targets.append((path, "tools/protocols", "tools.protocols"))
    violations: list[Violation] = []
    for path, rel_dir, bundle_pkg in targets:
        violations.extend(_check_bundled_file(root, path, rel_dir, bundle_pkg))
    return violations


def _check_plugin_no_patches_paths(root: Path) -> list[Violation]:
    violations: list[Violation] = []
    plugin_dir = root / "tools" / "nulz_vq_plugin"
    if not plugin_dir.is_dir():
        return violations
    for path in sorted(plugin_dir.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix not in {".py", ".toml", ".md"}:
            continue
        rel_path = path.relative_to(root).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _PATCHES_PATH_RE.search(line) or _PLUGIN_PATH_LITERAL_RE.search(line):
                violations.append(
                    Violation(
                        rel_path,
                        lineno,
                        "plugin-path-leak",
                        "tools/nulz_vq_plugin must not reference internal patches/ paths",
                    )
                )
    return violations


def check_repository(root: Path = ROOT) -> list[Violation]:
    """Check all layer boundaries, acyclicity, and isolation invariants under ``root``."""
    violations: list[Violation] = []
    edges: dict[str, set[str]] = defaultdict(set)

    for rel_dir, source_pkg in PACKAGE_DIRS:
        allowed = ALLOWED_DEPENDENCIES[source_pkg]
        for path in _iter_scoped_python_files(root, rel_dir):
            rel_path = path.relative_to(root).as_posix()
            pkg_parts = _file_package_parts(root, rel_dir, source_pkg, path)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
            if source_pkg == "kb":
                violations.extend(_check_kb_tools_ban(rel_path, tree))
            seen_on_line: set[tuple[int, str]] = set()
            for lineno, mod in _iter_imports(tree, pkg_parts):
                target_pkg = _classify_target(mod)
                if target_pkg is None:
                    if (
                        source_pkg in _ZERO_TOOLS_LAYERS
                        and (mod == "tools" or mod.startswith("tools."))
                        and (lineno, mod) not in seen_on_line
                    ):
                        seen_on_line.add((lineno, mod))
                        violations.append(
                            Violation(
                                rel_path,
                                lineno,
                                "layer-violation",
                                f"{source_pkg} must not import unclassified tools module {mod!r}",
                            )
                        )
                    continue
                if target_pkg == source_pkg:
                    continue
                edges[source_pkg].add(target_pkg)
                if target_pkg not in allowed and (lineno, target_pkg) not in seen_on_line:
                    seen_on_line.add((lineno, target_pkg))
                    violations.append(
                        Violation(
                            rel_path,
                            lineno,
                            "layer-violation",
                            f"{source_pkg} must not import {target_pkg} (via {mod})",
                        )
                    )

    violations.extend(
        Violation(
            "<architecture>",
            0,
            "cycle",
            "circular package dependency: " + " -> ".join(cycle),
        )
        for cycle in _find_cycles(edges)
    )

    violations.extend(_check_bundled_self_containment(root))
    violations.extend(_check_plugin_no_patches_paths(root))
    return violations


def main(argv: Sequence[str] | None = None) -> int:
    _ = argv
    violations = check_repository(ROOT)
    if violations:
        for item in violations:
            print(item.format(), file=sys.stderr)
        print(
            f"architecture gate: {len(violations)} violation(s) found",
            file=sys.stderr,
        )
        return 1
    print(f"architecture gate: PASS ({len(PACKAGE_DIRS)} layers verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
