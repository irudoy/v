"""Enforce layered package boundaries and acyclicity via stdlib AST inspection."""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]

# Directed package allowlist across the 11 architectural layers.
# Layer 0 (primitives/wire codecs): romcore, tools.protocols
# Self-contained flasher backend:   tools.hitachi_flasher
# Layer 1 (knowledge/diagnostics):  kb, tools.diagnostics
# Layer 2 (graph loaders/builders): tools.memgraph, patches
# Layer 3 (downstream tools/UI):    tools.logs, tools.mapkit, tools.romviz, tools.nulz_vq_plugin
ALLOWED_DEPENDENCIES: Mapping[str, frozenset[str]] = {
    "romcore": frozenset(),
    "tools.protocols": frozenset(),
    "tools.hitachi_flasher": frozenset(),
    "kb": frozenset({"romcore"}),
    "tools.diagnostics": frozenset({"romcore", "tools.protocols", "kb"}),
    "tools.memgraph": frozenset({"kb"}),
    "patches": frozenset({"romcore", "tools.protocols"}),
    "tools.logs": frozenset({"romcore", "tools.protocols"}),
    "tools.mapkit": frozenset({"romcore", "tools.protocols", "kb", "patches"}),
    "tools.romviz": frozenset({"romcore", "tools.protocols", "kb", "patches"}),
    "tools.nulz_vq_plugin": frozenset({"romcore", "tools.protocols", "tools.hitachi_flasher"}),
}

PACKAGE_DIRS: tuple[tuple[str, str], ...] = (
    ("tools/romcore/src/romcore", "romcore"),
    ("tools/protocols", "tools.protocols"),
    ("tools/hitachi_flasher", "tools.hitachi_flasher"),
    ("tools/kb/src/kb", "kb"),
    ("tools/diagnostics", "tools.diagnostics"),
    ("tools/memgraph", "tools.memgraph"),
    ("patches", "patches"),
    ("tools/logs", "tools.logs"),
    ("tools/mapkit", "tools.mapkit"),
    ("tools/romviz", "tools.romviz"),
    ("tools/nulz_vq_plugin", "tools.nulz_vq_plugin"),
)

BUNDLED_PROTOCOL_FILES: tuple[str, ...] = (
    "tools/protocols/__init__.py",
    "tools/protocols/crc16.py",
    "tools/protocols/live_tuning_protocol.py",
)

_PATCHES_PATH_RE = re.compile(r"(?:^|[\"'`(\s])patches/")
_PLUGIN_PATH_LITERAL_RE = re.compile(r'Path\(["\']patches["\']\)')

PATCH_FEATURE_PACKAGES: tuple[str, ...] = (
    "map_switching",
    "launch_control",
    "can_telemetry",
    "rotational_idle",
    "live_tuning",
)
PATCH_FACADE_CONSUMER_DIRS: tuple[str, ...] = (
    "tools/sh_elf_run",
    "tools/mapkit",
    "tools/romviz",
)
_PATCHES_CORE_FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "target_symbols",
        "registry",
        "_registry_romviz",
        "runtime_targets",
        "build_rom",
    }
)
_PATCHES_CORE_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "_runtime_targets_",
    "_build_rom_",
)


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
    """Map an imported module name to one of the scoped architectural layers."""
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


def _dynamic_import_target(node: ast.Call) -> str | None:
    """Return constant module name passed to `importlib.import_module("<const>")`."""
    func = node.func
    is_import_module = (
        isinstance(func, ast.Attribute)
        and func.attr == "import_module"
        and isinstance(func.value, ast.Name)
        and func.value.id == "importlib"
    ) or (isinstance(func, ast.Name) and func.id == "import_module")
    if not is_import_module or not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value:
        return first.value
    return None


def _iter_imports(
    tree: ast.AST,
    pkg_parts: Sequence[str] = (),
) -> Iterable[tuple[int, str]]:
    """Yield `(lineno, full_module_name)` for static and constant dynamic imports."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            for mod in _import_from_modules(node, pkg_parts):
                yield node.lineno, mod
        elif isinstance(node, ast.Call):
            target = _dynamic_import_target(node)
            if target is not None:
                yield node.lineno, target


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


def _is_sys_path_attr(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "path"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _check_sys_path_mutations(rel_path: str, tree: ast.AST) -> list[Violation]:
    """Forbid runtime `sys.path` mutations inside scoped production layers."""
    violations: list[Violation] = []
    mutators = frozenset({"append", "insert", "extend"})
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in mutators
            and _is_sys_path_attr(node.func.value)
        ):
            violations.append(
                Violation(
                    rel_path,
                    node.lineno,
                    "sys-path-mutation",
                    f"production layer must not mutate sys.path via sys.path.{node.func.attr}()",
                )
            )
        elif isinstance(node, ast.AugAssign) and _is_sys_path_attr(node.target):
            violations.append(
                Violation(
                    rel_path,
                    node.lineno,
                    "sys-path-mutation",
                    "production layer must not mutate sys.path in place",
                )
            )
        elif isinstance(node, ast.Assign):
            violations.extend(
                Violation(
                    rel_path,
                    node.lineno,
                    "sys-path-mutation",
                    "production layer must not assign to sys.path",
                )
                for target in node.targets
                if _is_sys_path_attr(target)
                or (isinstance(target, ast.Subscript) and _is_sys_path_attr(target.value))
            )
    return violations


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
        elif isinstance(node, ast.Call):
            target = _dynamic_import_target(node)
            if target is not None and (target == "tools" or target.startswith("tools.")):
                violations.append(
                    Violation(
                        rel_path,
                        node.lineno,
                        "kb-tools-ban",
                        f"kb package must not dynamically import {target!r}",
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


def _load_patch_feature_packages(root: Path) -> tuple[str, ...]:
    registry_path = root / "patches" / "features.toml"
    if not registry_path.is_file():
        return PATCH_FEATURE_PACKAGES
    raw = tomllib.loads(registry_path.read_text(encoding="utf-8"))
    entries = raw.get("feature", ())
    if not isinstance(entries, list):
        return PATCH_FEATURE_PACKAGES
    found = tuple(
        Path(str(row["directory"])).name
        for row in entries
        if isinstance(row, dict) and "directory" in row
    )
    return found or PATCH_FEATURE_PACKAGES


def _feature_internal_modules(
    root: Path,
    feature_packages: Sequence[str],
) -> dict[str, frozenset[str]]:
    """Map each patch feature package to the stems of its internal ``.py`` submodules."""
    result: dict[str, frozenset[str]] = {}
    for feature in feature_packages:
        feature_dir = root / "patches" / feature
        if not feature_dir.is_dir():
            result[feature] = frozenset()
            continue
        result[feature] = frozenset(
            path.stem for path in feature_dir.glob("*.py") if path.stem != "__init__"
        )
    return result


def _is_internal_feature_import(
    mod: str,
    internal_by_feature: Mapping[str, frozenset[str]],
    *,
    features: Iterable[str],
) -> tuple[str, str] | None:
    parts = mod.split(".")
    if len(parts) < 3 or parts[0] != "patches":
        return None
    feature, sub = parts[1], parts[2]
    if feature not in features:
        return None
    if sub in internal_by_feature.get(feature, ()):
        return feature, sub
    return None


def _check_retired_apply_clis(root: Path, feature_packages: Sequence[str]) -> list[Violation]:
    patches_dir = root / "patches"
    if not patches_dir.is_dir():
        return []
    violations: list[Violation] = []
    for feature in feature_packages:
        feature_dir = patches_dir / feature
        if not feature_dir.is_dir():
            continue
        violations.extend(
            Violation(
                apply_file.relative_to(root).as_posix(),
                0,
                "patches-apply-cli-retired",
                "standalone patches/*/apply_*.py CLIs are retired; use patches/build_rom.py",
            )
            for apply_file in sorted(feature_dir.glob("apply_*.py"))
        )
    return violations


def _is_forbidden_core_import(mod: str, feature_packages: Sequence[str]) -> str | None:
    parts = mod.split(".")
    if len(parts) < 2 or parts[0] != "patches":
        return None
    sub = parts[1]
    if sub in feature_packages or sub in _PATCHES_CORE_FORBIDDEN_MODULES:
        return f"patches.{sub}"
    if any(sub.startswith(prefix) for prefix in _PATCHES_CORE_FORBIDDEN_PREFIXES):
        return f"patches.{sub}"
    return None


def _check_patches_core_isolation(
    root: Path,
    feature_packages: Sequence[str],
) -> list[Violation]:
    """Forbid ``patches/core/`` from importing feature packages or higher-level orchestrators."""
    violations: list[Violation] = []
    rel_dir = "patches/core"
    for path in _iter_scoped_python_files(root, rel_dir):
        rel_path = path.relative_to(root).as_posix()
        pkg_parts = _file_package_parts(root, rel_dir, "patches.core", path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
        seen: set[tuple[int, str]] = set()
        for lineno, mod in _iter_imports(tree, pkg_parts):
            target = _is_forbidden_core_import(mod, feature_packages)
            if target is not None and (lineno, target) not in seen:
                seen.add((lineno, target))
                violations.append(
                    Violation(
                        rel_path,
                        lineno,
                        "patches-core-isolation",
                        f"patches.core must not import {target} (via {mod})",
                    )
                )
    return violations


def _check_patches_core_boundary(
    root: Path,
    feature_packages: Sequence[str],
    internal_by_feature: Mapping[str, frozenset[str]],
) -> list[Violation]:
    """Forbid any feature package from importing internal submodules of another feature."""
    violations: list[Violation] = []
    for feature in feature_packages:
        other_features = tuple(name for name in feature_packages if name != feature)
        rel_dir = f"patches/{feature}"
        for path in _iter_scoped_python_files(root, rel_dir):
            rel_path = path.relative_to(root).as_posix()
            pkg_parts = _file_package_parts(root, rel_dir, f"patches.{feature}", path)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
            seen: set[tuple[int, str, str]] = set()
            for lineno, mod in _iter_imports(tree, pkg_parts):
                hit = _is_internal_feature_import(mod, internal_by_feature, features=other_features)
                if hit is not None and (lineno, hit[0], hit[1]) not in seen:
                    seen.add((lineno, hit[0], hit[1]))
                    violations.append(
                        Violation(
                            rel_path,
                            lineno,
                            "patches-core-boundary",
                            f"patches.{feature} must not import patches.{hit[0]}.{hit[1]}; "
                            f"use patches.core or the public patches.{hit[0]} facade",
                        )
                    )
    return violations


def _check_patches_public_facades(
    root: Path,
    feature_packages: Sequence[str],
    internal_by_feature: Mapping[str, frozenset[str]],
) -> list[Violation]:
    """Require external tool consumers to import public patches facades, not internals."""
    violations: list[Violation] = []
    for rel_dir in PATCH_FACADE_CONSUMER_DIRS:
        for path in _iter_scoped_python_files(root, rel_dir):
            rel_path = path.relative_to(root).as_posix()
            pkg_parts = _file_package_parts(root, rel_dir, rel_dir.replace("/", "."), path)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
            seen: set[tuple[int, str, str]] = set()
            for lineno, mod in _iter_imports(tree, pkg_parts):
                hit = _is_internal_feature_import(
                    mod, internal_by_feature, features=feature_packages
                )
                if hit is not None and (lineno, hit[0], hit[1]) not in seen:
                    seen.add((lineno, hit[0], hit[1]))
                    violations.append(
                        Violation(
                            rel_path,
                            lineno,
                            "patches-public-facade",
                            f"{rel_dir} must import public patches.{hit[0]} or patches.core "
                            f"instead of internal module patches.{hit[0]}.{hit[1]}",
                        )
                    )
    return violations


def _romviz_node_kb_targets(node: ast.AST, pkg_parts: Sequence[str]) -> list[str]:
    if isinstance(node, ast.Call):
        dynamic = _dynamic_import_target(node)
        if dynamic is not None and (dynamic == "kb" or dynamic.startswith("kb.")):
            return [dynamic] if dynamic != "kb.api" else []
        return []
    if isinstance(node, ast.Import):
        return [
            alias.name
            for alias in node.names
            if (alias.name == "kb" or alias.name.startswith("kb.")) and alias.name != "kb.api"
        ]
    if not isinstance(node, ast.ImportFrom):
        return []
    base = (
        _resolve_relative_import(pkg_parts, node.level, node.module)
        if node.level
        else (node.module or "")
    )
    if base == "kb":
        return [f"kb.{alias.name}" for alias in node.names if alias.name != "api"]
    return [base] if base.startswith("kb.") and base != "kb.api" else []


def _private_kb_targets(node: ast.AST, pkg_parts: Sequence[str]) -> list[str]:
    if isinstance(node, ast.Call):
        dynamic = _dynamic_import_target(node)
        return [dynamic] if dynamic is not None and dynamic.startswith("kb._") else []
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names if alias.name.startswith("kb._")]
    if not isinstance(node, ast.ImportFrom):
        return []
    base = (
        _resolve_relative_import(pkg_parts, node.level, node.module)
        if node.level
        else (node.module or "")
    )
    if base == "kb":
        return [f"kb.{alias.name}" for alias in node.names if alias.name.startswith("_")]
    return [base] if base.startswith("kb._") else []


def _check_private_kb_imports(
    rel_path: str, tree: ast.AST, pkg_parts: Sequence[str]
) -> list[Violation]:
    violations: list[Violation] = []
    seen: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 0)
        for target in _private_kb_targets(node, pkg_parts):
            if (lineno, target) not in seen:
                seen.add((lineno, target))
                violations.append(
                    Violation(
                        rel_path,
                        lineno,
                        "kb-private-import",
                        f"production code outside kb must not import private module {target!r}",
                    )
                )
    return violations


def _romviz_kb_violations(
    rel_path: str,
    tree: ast.AST,
    pkg_parts: Sequence[str],
) -> list[Violation]:
    violations: list[Violation] = []
    seen: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 0)
        for target in _romviz_node_kb_targets(node, pkg_parts):
            if (lineno, target) in seen:
                continue
            seen.add((lineno, target))
            violations.append(
                Violation(
                    rel_path,
                    lineno,
                    "romviz-kb-api-only",
                    f"tools.romviz must import kb.api rather than {target!r}",
                )
            )
    return violations


def _check_romviz_kb_api_only(root: Path) -> list[Violation]:
    """Require `tools/romviz/` to access `kb` exclusively through `kb.api`."""
    violations: list[Violation] = []
    rel_dir = "tools/romviz"
    for path in _iter_scoped_python_files(root, rel_dir):
        rel_path = path.relative_to(root).as_posix()
        pkg_parts = _file_package_parts(root, rel_dir, "tools.romviz", path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel_path)
        violations.extend(_romviz_kb_violations(rel_path, tree, pkg_parts))
    return violations


def _check_patches_internal_boundaries(root: Path) -> list[Violation]:
    """Enforce #310 boundaries: no apply_* CLIs, core isolation, and public feature facades."""
    feature_packages = _load_patch_feature_packages(root)
    internal_by_feature = _feature_internal_modules(root, feature_packages)
    return [
        *_check_retired_apply_clis(root, feature_packages),
        *_check_patches_core_isolation(root, feature_packages),
        *_check_patches_core_boundary(root, feature_packages, internal_by_feature),
        *_check_patches_public_facades(root, feature_packages, internal_by_feature),
    ]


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
            violations.extend(_check_sys_path_mutations(rel_path, tree))
            if source_pkg == "kb":
                violations.extend(_check_kb_tools_ban(rel_path, tree))
            else:
                violations.extend(_check_private_kb_imports(rel_path, tree, pkg_parts))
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
    violations.extend(_check_romviz_kb_api_only(root))
    violations.extend(_check_patches_internal_boundaries(root))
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
