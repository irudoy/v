"""Keep artifact names under tmp/local-results when storage uses another disk."""

from __future__ import annotations

from pathlib import Path

RESULTS = Path("tmp/local-results")
LEGACY_RESULTS = Path("local-results")


def results_root(root: Path | str) -> Path:
    root_path = Path(root).resolve()
    alias = root_path / RESULTS
    try:
        physical = alias.resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError("the tmp/local-results link cannot be resolved") from error
    if root_path.is_relative_to(physical):
        raise ValueError("tmp/local-results cannot contain the checkout or its ancestors")
    if any(path.is_symlink() for path in (alias.parent, alias)) and not physical.is_dir():
        raise ValueError("the linked tmp/local-results directory is unavailable")
    if alias.exists() and not alias.is_dir():
        raise ValueError("tmp/local-results must be a directory")
    return physical


def _resolve_owned(path: Path, physical: Path, root: Path, results: Path) -> Path:
    if path.is_relative_to(root / RESULTS):
        if not physical.is_relative_to(results):
            raise ValueError("a local artifact link escapes tmp/local-results")
        return path
    if path.is_relative_to(results):
        if not physical.is_relative_to(results):
            raise ValueError("a local artifact link escapes tmp/local-results")
        return root / RESULTS / path.relative_to(results)
    if physical.is_relative_to(root):
        return physical
    if physical.is_relative_to(results):
        return root / RESULTS / physical.relative_to(results)
    raise ValueError("an artifact must belong to the checkout or its tmp/local-results directory")


def owned(path: Path | str, root: Path | str) -> Path:
    """Return a checkout-local name after checking its physical destination.

    An external path is owned only through the configured tmp/local-results
    root. Nested links cannot escape that root. Physical external paths use
    the canonical checkout-relative name.
    """
    root_path, target = Path(root).resolve(), Path(path)
    if ".." in target.parts:
        raise ValueError("a local artifact cannot traverse parent directories")
    if not target.is_absolute():
        target = root_path / target
    if target.is_relative_to(root_path / LEGACY_RESULTS):
        raise ValueError("new artifacts must use tmp/local-results instead of local-results")
    try:
        physical = target.resolve()
        results = results_root(root_path)
    except (OSError, RuntimeError) as error:
        raise ValueError("a local artifact link cannot be resolved") from error
    if physical.is_relative_to(root_path / LEGACY_RESULTS):
        raise ValueError("new artifacts must use tmp/local-results instead of local-results")
    return _resolve_owned(target, physical, root_path, results)


def read_path(path: Path | str, root: Path | str) -> Path:
    """Read historical artifact names without a root-level compatibility link."""
    root_path, target = Path(root).resolve(), Path(path)
    if ".." in target.parts:
        raise ValueError("a local artifact cannot traverse parent directories")
    if not target.is_absolute():
        target = root_path / target
    legacy = root_path / LEGACY_RESULTS
    if target.is_relative_to(legacy):
        target = root_path / RESULTS / target.relative_to(legacy)
    if target.is_relative_to(root_path / RESULTS):
        return owned(target, root_path)
    return target


def container_directories(root: Path | str) -> list[Path]:
    """Expose a linked results directory at the absolute target of its link."""
    root_path = Path(root).resolve()
    physical = results_root(root_path)
    if physical != root_path / RESULTS:
        return [physical]
    return []


def relative(path: Path | str, root: Path | str) -> str:
    return owned(path, root).relative_to(Path(root).resolve()).as_posix()
