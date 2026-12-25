"""Static guardrails that keep the pytest suite fast, scoped, and non-redundant."""

import ast
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "pyproject.toml"
KB_TESTS_DIR = ROOT / "tools" / "kb" / "tests"
LOGS_TESTS_DIR = ROOT / "tools" / "logs" / "tests"

CHANGED_FAIL_RE = re.compile(r"^test_changed_.*_fail")
ROAD_LOG_DIR_RE = re.compile(r"^logs-\d")
REAL_KB_MODEL_NAMES = {"kb_model", "native_model"}
SUBPROCESS_FUNCS = {"run", "Popen", "call", "check_call", "check_output"}


def _test_directories() -> list[Path]:
    with PYPROJECT.open("rb") as handle:
        data = tomllib.load(handle)
    return [ROOT / rel for rel in data["tool"]["pytest"]["ini_options"]["testpaths"]]


def _iter_test_files() -> list[Path]:
    files: list[Path] = []
    for directory in _test_directories():
        if directory.is_dir():
            files.extend(sorted(directory.glob("test_*.py")))
    return files


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        if parent is not None:
            return f"{parent}.{node.attr}"
    return None


def _uses_real_kb_model(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.arg) and child.arg in REAL_KB_MODEL_NAMES:
            return True
        if isinstance(child, ast.Name) and child.id in REAL_KB_MODEL_NAMES:
            return True
        if isinstance(child, ast.Call) and _dotted_name(child.func) in {
            "compile.build",
            "kb_compile.build",
        }:
            return True
    return False


def _has_subjects_keyword(call: ast.Call) -> bool:
    return any(kw.arg == "subjects" for kw in call.keywords)


def _has_hardware_record_marker(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "hardware_record":
            return True
    return False


def _string_list(node: ast.AST) -> list[str] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    values: list[str] = []
    for element in node.elts:
        if isinstance(element, ast.Constant) and isinstance(element.value, str):
            values.append(element.value)
        else:
            return None
    return values


def test_pyproject_enforces_fast_test_limits():
    with PYPROJECT.open("rb") as handle:
        opts = tomllib.load(handle)["tool"]["pytest"]["ini_options"]
    addopts = opts.get("addopts", [])
    assert "tools.pytest_timeout_guard" in addopts
    timeout = float(opts.get("fast_test_timeout", 0))
    budget = float(opts.get("fast_test_budget", 0))
    graph_timeout = float(opts.get("graph_test_timeout", 0))
    assert 0 < timeout <= 180, f"fast_test_timeout should stay bounded (<=180s), got {timeout}"
    assert 0 < budget <= timeout, (
        f"fast_test_budget ({budget}) must be positive and <= timeout ({timeout})"
    )
    assert timeout <= graph_timeout <= 600, (
        f"graph_test_timeout ({graph_timeout}) must be between "
        f"fast_test_timeout ({timeout}) and 600s"
    )


def test_kb_tests_scope_real_model_levels_and_homology_checks():
    violations: list[str] = []
    for path in sorted(KB_TESTS_DIR.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for top in tree.body:
            if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scopes = [(top, _uses_real_kb_model(top))]
            elif isinstance(top, ast.ClassDef):
                class_uses_real = _uses_real_kb_model(top)
                scopes = [
                    (member, class_uses_real or _uses_real_kb_model(member))
                    for member in top.body
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
            else:
                continue
            for fn, uses_real in scopes:
                if not uses_real:
                    continue
                for node in ast.walk(fn):
                    if not isinstance(node, ast.Call):
                        continue
                    callee = _dotted_name(node.func)
                    if callee in {"levels.check", "checks.homology"} and not _has_subjects_keyword(
                        node
                    ):
                        rel = path.relative_to(ROOT)
                        violations.append(
                            f"{rel}:{node.lineno} {fn.name}: {callee}(...) on the real KB model "
                            "must pass subjects=..."
                        )
    assert not violations, "\n".join(violations)


def test_kb_tests_do_not_add_unreferenced_byte_flip_mutation_matrices():
    violations: list[str] = []
    for path in sorted(KB_TESTS_DIR.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and CHANGED_FAIL_RE.match(
                node.name
            ):
                rel = path.relative_to(ROOT)
                violations.append(
                    f"{rel}:{node.lineno}: {node.name} looks like an unreferenced "
                    "byte-flip mutation test"
                )
    assert not violations, "\n".join(violations)


def test_road_log_record_tests_carry_hardware_record_marker():
    violations: list[str] = []
    for path in _iter_test_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        is_record_file = path.parent == LOGS_TESTS_DIR and path.name.endswith("_record.py")
        references_road_logs = any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and ROAD_LOG_DIR_RE.match(node.value)
            for node in ast.walk(tree)
        )
        if (is_record_file or references_road_logs) and not _has_hardware_record_marker(tree):
            rel = path.relative_to(ROOT)
            violations.append(
                f"{rel}: road-log/hardware record audit must be marked with "
                "pytest.mark.hardware_record"
            )
    assert not violations, "\n".join(violations)


def test_tests_do_not_duplicate_make_check_via_subprocess():
    violations: list[str] = []
    for path in _iter_test_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = _dotted_name(node.func)
            if callee not in {f"subprocess.{fn}" for fn in SUBPROCESS_FUNCS}:
                continue
            if not node.args:
                continue
            argv = _string_list(node.args[0])
            if argv is None or not argv:
                continue
            duplicates_gate = (
                argv[:2] == ["make", "check"]
                or (len(argv) >= 4 and argv[:4] == ["uv", "run", "kb", "check"])
                or any(arg.endswith("run_checks.py") for arg in argv)
            )
            if duplicates_gate:
                rel = path.relative_to(ROOT)
                violations.append(
                    f"{rel}:{node.lineno}: subprocess invocation {argv!r} duplicates `make check`"
                )
    assert not violations, "\n".join(violations)
