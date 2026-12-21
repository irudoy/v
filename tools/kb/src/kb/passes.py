"""The inputs of the checks and the record of their passes, which `kb check
--changed` compares (tools/kb/SPEC.md, section 13).

The inputs of a check are the files that it reads, those of the checks whose
results it reads included, and the source and configuration of `kb`: the
model checks read the model, which compiles from the inputs of the
fingerprint, the census registries of L0, and the Python files that the
`test` evidence of the model names, and the `projections` check renders the
model and reads every tracked file. `.kb/cache/checks.json` records for each
check the digest of its inputs when it last passed and the files it read
beyond those it states in advance; `kb check --changed` runs a check whose
digest differs from the recorded one.

`.kb/cache/issues.json` records the issues of the model checks of the
working tree with the digest of the stated inputs of every model check, so
the plans of writes over unchanged sources compute the issues of their base
model once (`kb.write.refusals`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb import checks, fingerprint, l0, levels, lock, match, project, repo, sites
from kb.model import Issue, Model

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

RECORD = repo.STATE / "cache" / "checks.json"
ISSUES = repo.STATE / "cache" / "issues.json"
KB = "tools/kb"
# Directories under tools/kb that no check reads.
UNREAD = {"tests", "__pycache__", ".pytest_cache"}
# The value of a tracked directory, a submodule, whose content no check reads.
DIRECTORY = "directory"


def model(root: Path = repo.ROOT) -> set[str]:
    """The files that a model check reads before its evidence names others:
    the inputs of the fingerprint and the census registries of L0."""
    config = repo.config(root)
    return set(fingerprint.inputs(root)) | {
        str(settings["interp"]) for settings in config["l0"].get("census", {}).values()
    }


def _projections(root: Path) -> set[str]:
    return set(project.tracked(root)) | model(root)


def _levels(root: Path) -> set[str]:
    return model(root) | {levels.HARDWARE.as_posix()}


# The files that a check reads, other than those of `kb` itself; a check
# that is not listed reads the model.
INPUTS: dict[str, Callable[[Path], Iterable[str]]] = {
    "l0": l0.inputs,
    "sites": sites.inputs,
    "levels": _levels,
    "projections": _projections,
    "guard": project.tracked,
}


def common(root: Path = repo.ROOT) -> set[str]:
    """The source and configuration of `kb`, which every check reads."""
    base = root / KB
    return {
        path.relative_to(root).as_posix()
        for path in base.rglob("*")
        if path.is_file() and not UNREAD & set(path.relative_to(base).parts)
    }


class Passes:
    """The digests of the inputs of the checks at their last passes."""

    def __init__(self, root: Path = repo.ROOT) -> None:
        self.root = root
        self.path = root / RECORD
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            self.passed: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            self.passed = {}
        self.hashes = fingerprint.Hashes(root)
        self.lists: dict[Callable[[Path], Iterable[str]], set[str]] = {}
        self._dirty: dict[str, dict[str, Any] | None] = {}

    def inputs(self, name: str) -> set[str]:
        """The input paths that a check states in advance."""
        function = INPUTS.get(name, model)
        if function not in self.lists:
            self.lists[function] = set(function(self.root))
        if common not in self.lists:
            self.lists[common] = common(self.root)
        return self.lists[function] | self.lists[common]

    def read(self, name: str) -> list[str]:
        """The files that a check read at its last pass beyond its stated
        inputs."""
        entry = self.passed.get(name)
        return [str(item) for item in entry["read"]] if isinstance(entry, dict) else []

    def value(self, path: str) -> str:
        """The blob hash of an input file, or the value of a directory."""
        if path == repo.CATALOG.as_posix():
            return str(fingerprint.catalog_blob(self.root))
        if (self.root / path).is_dir():
            return DIRECTORY
        return str(self.hashes.of(path))

    def digest(self, name: str, read: Iterable[str] | None = None) -> str:
        """The digest of the current inputs of a check, with the files it
        read beyond them, by default those of its last pass."""
        paths = self.inputs(name) | set(self.read(name) if read is None else read)
        return str(fingerprint.digest((path, self.value(path)) for path in paths))

    def unchanged(self, name: str, value: str) -> bool:
        """Whether the check passed with the inputs of this digest."""
        entry = self.passed.get(name)
        return isinstance(entry, dict) and bool(entry["digest"] == value)

    def run(
        self,
        name: str,
        check: Callable[[Path], list[Any]],
        changed: bool = False,  # noqa: FBT001, FBT002
    ) -> list[Any] | None:
        """The failures of a check, or None when `changed` and its inputs are
        those of its last pass; record the digest of a pass and forget the
        check after a failure."""
        digest = self.digest(name)
        if changed and self.unchanged(name, digest):
            return None
        match.READ.clear()
        failures = check(self.root)
        read = sorted(match.READ - self.inputs(name))
        if read != self.read(name):
            digest = self.digest(name, read)
        if failures:
            self.passed.pop(name, None)
            self._dirty[name] = None
        else:
            entry = {"digest": digest, "read": read}
            self.passed[name] = entry
            self._dirty[name] = entry
        return failures

    def save(self) -> None:
        self.hashes.save()
        if not self._dirty and self.path.is_file():
            return
        with lock.cache_lock(self.path):
            try:
                current = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(current, dict):
                    current = {}
            except (OSError, ValueError):
                current = {}
            for name, entry in self._dirty.items():
                if entry is None:
                    current.pop(name, None)
                else:
                    current[name] = entry
            with repo.cache_output(self.path) as output:
                output.write(json.dumps(current, indent=1, sort_keys=True) + "\n")
            self.passed = current
            self._dirty.clear()


def _model_inputs(record: Passes) -> set[str]:
    """The stated inputs of every model check of `kb.checks.CHECKS`, such as
    the hardware results that `levels` reads, with the source and
    configuration of `kb`."""
    found: set[str] = set()
    return found.union(*(record.inputs(name) for name in checks.CHECKS))


def sources(root: Path = repo.ROOT, read: Iterable[str] = ()) -> str:
    """The digest of the stated inputs of the model checks and the files
    `read` beyond them."""
    record = Passes(root)
    found = str(
        fingerprint.digest((path, record.value(path)) for path in _model_inputs(record) | set(read))
    )
    record.hashes.save()
    return found


def registry_sources(record: Passes) -> dict[str, str]:
    """Stated plan inputs before the plan discovers evidence dependencies.

    Matching and site checks use the accessor files of the tracked census
    registries. A batch export can publish new files and update its manifest
    ahead of those registries. Reads of manifests and their listed files by
    reconciliation or search evidence are recorded separately.
    """
    root = record.root
    paths = _model_inputs(record)
    census_outputs = {
        path
        for path in paths
        if path.startswith(f"{repo.L0}/")
        and (Path(path).name == l0.MANIFEST or Path(path).name.startswith("accessors."))
    }
    paths -= census_outputs
    layouts = repo.layouts(root)
    for layout in repo.config(root)["l0"].get("census", {}):
        if layout not in layouts:
            continue
        plan = l0.census(layout, root)
        paths.update(
            (repo.L0 / layout / l0.Census.file(kernel)).as_posix() for kernel in plan.kernels
        )
    return {path: record.value(path) for path in paths}


def _issue_record(root: Path) -> dict[str, Any]:
    try:
        found = json.loads((root / ISSUES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    valid = (
        isinstance(found, dict)
        and isinstance(found.get("read"), list)
        and isinstance(found.get("issues"), list)
    )
    return found if valid else {}


def checked(root: Path = repo.ROOT) -> str:
    """The digest of the inputs of the model checks of the working tree, with
    the files that the recorded checks read beyond their stated inputs."""
    return sources(root, _issue_record(root).get("read", ()))


def issues(
    model_obj: Model,
    digest: str,
    compute: Callable[[Model], dict[tuple[Any, ...], Issue]],
) -> dict[tuple[Any, ...], Issue]:
    """`compute(model)`, the {key: issue} of the model checks of `model`, the
    model of the working tree whose inputs had `digest` (`checked`) when it
    compiled. The record of `.kb/cache/issues.json` serves while its digest
    is `digest`; a computed result replaces it unless an input changes while
    the checks run."""
    root = model_obj.root
    record = _issue_record(root)
    if record.get("digest") == digest:
        for path in record["read"]:
            match.record_input(root, path)
        return {tuple(key): Issue(*fields) for key, fields in record["issues"]}
    held = set(match.READ)
    match.READ.clear()
    try:
        found = compute(model_obj)
        read = sorted(match.READ - _model_inputs(Passes(root)))
    finally:
        match.READ.update(held)
    if sources(root, record.get("read", ())) == digest:
        entry = {
            "digest": sources(root, read),
            "read": read,
            "issues": [
                [list(key), [issue.check, issue.path, issue.subject, issue.message]]
                for key, issue in sorted(found.items())
            ],
        }
        with repo.cache_output(root / ISSUES) as output:
            output.write(json.dumps(entry, indent=1) + "\n")
    return found
