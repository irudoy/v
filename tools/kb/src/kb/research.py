"""Lossless source-bound records of unresolved chain semantics.

An archived source statement provides provenance for an open question. It is
not arithmetic, executable evidence, a typed condition or a claim promotion.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tomllib
from copy import deepcopy
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from kb import refs, repo, store
from kb.arithmetic import Grammar
from kb.model import MEANING_REF, Model, SymbolKey

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

COMMIT = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
CHAIN_PATH = re.compile(r"kb/chain/[a-z][a-z0-9_-]*\.toml")
KEYS = frozenset(
    ("state", "source_commit", "source_path", "source_sha256", "order", "step_sha256", "original")
)
SPEC_RELOCATIONS = {
    "defs/JK08A.cvtc.md": "defs/analysis/valve-timing/JK08A.cvtc.md",
    "defs/JK08A.ignition-state.md": "defs/analysis/ignition/JK08A.ignition-state.md",
    "defs/JK08A.throttle-control.md": "defs/analysis/throttle/JK08A.throttle-control.md",
    "defs/JK08A.work-support.md": "defs/analysis/diagnostics/JK08A.work-support.md",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def exact_step(step: Mapping[str, Any]) -> str:
    """A deterministic encoding of every original field, including absence."""
    return json.dumps(step, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def archive(
    step: Mapping[str, Any],
    source: bytes,
    commit: str,
    path: str,
    order: int,
) -> dict[str, Any]:
    """Record a complete source step without inferring its semantics."""
    original = exact_step(step)
    return {
        "state": "unresolved",
        "source_commit": commit,
        "source_path": path,
        "source_sha256": sha256(source),
        "order": order,
        "step_sha256": sha256(original.encode()),
        "original": original,
    }


def reference_binding(text: object, model: Model, home: str) -> SymbolKey | None:
    """A current or retained alias must resolve to one exact owned symbol."""
    if not isinstance(text, str):
        return None
    full = refs.FULL.fullmatch(text)
    named = MEANING_REF.fullmatch(text)
    match = full if full is not None else named
    if match is None:
        return None
    layout = str(full.group("layout")) if full is not None else home
    found: set[SymbolKey] = set()
    for symbol in model.symbols.values():
        if symbol.layout != layout or symbol.kind != match.group("kind"):
            continue
        if full is not None and symbol.address != int(str(full.group("address")), 16):
            continue
        owner = symbol.meaning
        if owner is None:
            continue
        aliases = {owner.name, symbol.name, symbol.generated, *symbol.former}
        aliases.update(name for name, _, _ in owner.other_names)
        if match.group("name") in aliases:
            found.add(symbol.key)
    return next(iter(found)) if len(found) == 1 else None


def _same_binding_key(
    key: str,
    expected_val: object,
    actual_val: object,
    model: Model,
    home: str,
) -> bool:
    if expected_val == actual_val:
        return True
    if key == "specs":
        return (
            isinstance(expected_val, list)
            and all(isinstance(path, str) for path in expected_val)
            and [SPEC_RELOCATIONS.get(path, path) for path in expected_val] == actual_val
        )
    if key not in ("from", "to", "via"):
        return False
    left = expected_val if key == "via" else [expected_val]
    right = actual_val if key == "via" else [actual_val]
    if not isinstance(left, list) or not isinstance(right, list) or len(left) != len(right):
        return False
    return all(
        (before := reference_binding(old, model, home)) is not None
        and before == reference_binding(new, model, home)
        for old, new in zip(left, right, strict=True)
    )


def same_binding(
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
    model: Model | None,
    home: str,
) -> bool:
    """Accept exact symbol aliases and registered moves of archived specs."""
    if expected == actual:
        return True
    if model is None or set(expected) != set(actual):
        return False
    return all(_same_binding_key(key, expected[key], actual[key], model, home) for key in expected)


def _validate_digests(record: Mapping[str, Any], source: bytes) -> str | None:
    error: str | None = None
    for key in ("source_sha256", "step_sha256"):
        if not isinstance(record[key], str) or not SHA256.fullmatch(record[key]):
            error = f"research {key} must be one complete SHA-256"
            break
    if error is None and not isinstance(record["original"], str):
        error = "research original must encode the complete original step"
    elif error is None and sha256(source) != record["source_sha256"]:
        error = "research source bytes do not match the immutable source digest"
    elif error is None and sha256(record["original"].encode()) != record["step_sha256"]:
        error = "research original-step digest differs"
    return error


def _validate_metadata(
    record: object,
    source: bytes,
    path: str,
    order: int,
) -> str | None:
    if not isinstance(record, dict) or set(record) != KEYS:
        return "research needs exactly its declared source and original-step keys"
    if record["state"] != "unresolved":
        return "research state must remain unresolved; it provides no semantic proof"
    if not isinstance(record["source_commit"], str) or not COMMIT.fullmatch(
        record["source_commit"]
    ):
        return "research source_commit must name one complete immutable commit"
    if record["source_path"] != path or not CHAIN_PATH.fullmatch(path):
        return "research source_path must be the exact owning chain file"
    if type(record["order"]) is not int or record["order"] != order or order < 1:
        return "research order must match the complete ordered step"
    return _validate_digests(record, source)


def _validate_original_content(  # noqa: PLR0913, PLR0917
    record: Mapping[str, Any],
    original: object,
    historical: object,
    current: Mapping[str, Any],
    grammar: Any,  # noqa: ANN401
    model: Model | None,
    home: str,
) -> str | None:
    if not isinstance(original, dict) or exact_step(original) != record["original"]:
        return "research original is not a canonical complete step"
    if original != historical:
        return "research does not preserve the exact historical source step"
    note = original.get("note")
    if not isinstance(note, str) or not grammar.validate(note):
        return "research must retain an unresolved original prose note"
    if "research" in original:
        return "research archives cannot nest or restate an existing archive"
    expected = {key: value for key, value in original.items() if key != "note"}
    actual = {key: value for key, value in current.items() if key != "research"}
    if not same_binding(expected, actual, model, home):
        return "research changes or loses original binding, order, conditions or metadata"
    return None


def validate(  # noqa: PLR0913, PLR0917
    record: object,
    current: Mapping[str, Any],
    source: bytes,
    grammar: Any,  # noqa: ANN401
    path: str,
    order: int,
    *,
    model: Model | None = None,
    home: str = "7mfk",
) -> str | None:
    """Refuse lost fields, changed binding, unsupported resolution and sources."""
    meta_error = _validate_metadata(record, source, path, order)
    if meta_error is not None:
        return meta_error
    assert isinstance(record, dict)  # noqa: S101
    try:
        original = json.loads(record["original"])
        historical = tomllib.loads(source.decode("utf-8"))["step"][order - 1]
    except (ValueError, UnicodeDecodeError, KeyError, IndexError, TypeError) as error:
        return f"research original source is malformed: {error}"
    return _validate_original_content(record, original, historical, current, grammar, model, home)


@lru_cache(maxsize=256)
def historical_source(root: Path, commit: str, path: str) -> bytes:
    """Read a validated immutable Git source through the primary knowledge API."""
    if not COMMIT.fullmatch(commit) or not CHAIN_PATH.fullmatch(path):
        raise repo.KbError("invalid research historical source", code=3)
    git = shutil.which("git") or "git"
    result = subprocess.run(  # noqa: S603
        [git, "show", f"{commit}:{path}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise repo.KbError(f"research source {commit}:{path} is unavailable", code=3)
    return result.stdout


def _check_resolved_step(  # noqa: PLR0913, PLR0917
    before: Model,
    after: Model,
    entity_key: str,
    step_no: int,
    step: Mapping[str, Any],
    target: Mapping[str, Any] | None,
    before_home: str,
    after_home: str,
) -> str | None:
    if (
        target is None
        or "research" in target
        or not isinstance(target.get("note"), str)
        or not target["note"].strip()
    ):
        return (
            f"{entity_key} step {step_no}: resolved step must drop research "
            "and provide a verified arithmetic note"
        )
    if any(target.get(field) != step.get(field) for field in ("effect", "sign", "specs")):
        return (
            f"{entity_key} step {step_no}: resolving research cannot change effect, sign, or specs"
        )
    original_binding = step_binding(before, step, before_home)
    replacement_binding = step_binding(after, target, after_home)
    if original_binding is None or original_binding != replacement_binding:
        return (
            f"{entity_key} step {step_no}: resolving research cannot change "
            "its owned SymbolKey bindings"
        )
    return None


def preservation(
    before: Model,
    after: Model,
    *,
    resolved: frozenset[tuple[str, int]] = frozenset(),
) -> list[str]:
    """Existing unresolved records cannot disappear or change in a batch
    unless explicitly resolved to verified chain arithmetic."""
    failures: list[str] = []
    for key, entity in before.entities.items():
        if entity.kind != "chain":
            continue
        replacement = after.entities.get(key)
        before_home = str(getattr(entity, "props", {}).get("home", "7mfk"))
        after_home = (
            str(getattr(replacement, "props", {}).get("home", "7mfk"))
            if replacement is not None
            else "7mfk"
        )
        for index, step in enumerate(entity.steps):
            held = step.get("research")
            if held is None:
                continue
            target = (
                replacement.steps[index]
                if replacement is not None and index < len(replacement.steps)
                else None
            )
            if (entity.key, index + 1) in resolved:
                error = _check_resolved_step(
                    before, after, entity.key, index + 1, step, target, before_home, after_home
                )
                if error is not None:
                    failures.append(error)
                continue
            current = target.get("research") if target is not None else None
            if current != held:
                failures.append(
                    f"{entity.key} step {index + 1}: an unresolved source record "
                    "cannot be removed or changed"
                )
                continue
            original_binding = step_binding(before, step, before_home)
            replacement_binding = (
                step_binding(after, target, after_home) if target is not None else None
            )
            if original_binding is None or original_binding != replacement_binding:
                failures.append(
                    f"{entity.key} step {index + 1}: an unresolved source record "
                    "cannot change its owned SymbolKey bindings"
                )
    return failures


def step_binding(
    model: Model,
    step: Mapping[str, Any],
    home: str,
) -> tuple[SymbolKey, SymbolKey, tuple[SymbolKey, ...]] | None:
    """Exact before/after symbol identities, including unchanged named references."""

    def binding(value: object) -> SymbolKey | None:
        if isinstance(value, SymbolKey):
            return value if value in model.symbols else None
        return reference_binding(value, model, home)

    source, target = binding(step.get("from")), binding(step.get("to"))
    calls: list[SymbolKey] = []
    for value in step.get("via", ()):
        resolved_call = binding(value)
        if resolved_call is None:
            return None
        calls.append(resolved_call)
    if source is None or target is None:
        return None
    return source, target, tuple(calls)


def restore(document: Mapping[str, Any]) -> dict[str, Any]:
    """The complete original document represented by unresolved records."""
    original: dict[str, Any] = deepcopy(dict(document))
    for index, step in enumerate(original.get("step", ())):
        if "research" in step:
            try:
                original["step"][index] = json.loads(step["research"]["original"])
            except (ValueError, TypeError, KeyError) as error:
                raise repo.KbError(
                    f"cannot restore the original step {index + 1}: {error}", code=3
                ) from error
    return original


def transfer(
    document: Mapping[str, Any],
    source: bytes,
    grammar: Any,  # noqa: ANN401
    commit: str,
    path: str,
) -> tuple[dict[str, Any], int]:
    """Prepare lossless note transfer without changing any other source fact."""
    historical = tomllib.loads(source.decode("utf-8"))
    if restore(document) != historical:
        raise repo.KbError(
            f"{path}: current facts differ from the immutable transfer source", code=3
        )
    result: dict[str, Any] = deepcopy(dict(document))
    count = 0
    for order, step in enumerate(result.get("step", ()), 1):
        if "research" in step:
            failure = validate(step["research"], step, source, grammar, path, order)
            if failure is not None:
                raise repo.KbError(f"{path} step {order}: {failure}", code=3)
            continue
        note = step.get("note")
        if note is not None and not isinstance(note, str):
            raise repo.KbError(f"{path} step {order}: note must be a string", code=3)
        if note is None or grammar.validate(note) is None:
            continue
        step["research"] = archive(step, source, commit, path, order)
        del step["note"]
        failure = validate(step["research"], step, source, grammar, path, order)
        if failure is not None:
            raise repo.KbError(f"{path} step {order}: {failure}", code=3)
        count += 1
    if restore(result) != historical:
        raise repo.KbError(f"{path}: transfer loses original source facts", code=3)
    return result, count


def operations(
    model: Model,
    commit: str,
    root: Path = repo.ROOT,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One primary writer batch for all unresolved chain statements."""
    if not COMMIT.fullmatch(commit):
        raise repo.KbError("transfer source must be a complete immutable commit", code=2)
    grammar = Grammar(model.config)
    ops: list[dict[str, Any]] = []
    inventory: list[dict[str, Any]] = []
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "chain":
            continue
        path = store.path_of(kind, slug)
        document = store.load(root, path, model.overlay)
        source = historical_source(root, commit, path.as_posix())
        prepared, count = transfer(document, source, grammar, commit, path.as_posix())
        if count:
            ops.append({"cmd": "set", "ref": entity.key, "keys": {"step": prepared["step"]}})
            inventory.append(
                {"path": path.as_posix(), "statements": count, "source_sha256": sha256(source)}
            )
    return ops, inventory
