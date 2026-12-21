"""Recorded former references and address changes of runtime profile keys.

Entity files own former references. Git records the previous declarations of
profile keys; current feature targets associate those keys with a meaning.
History entries describe declarations and retain their source commit.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from kb import repo, store
from kb.adapters import profiles as profiles_adapter
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


class _GraphRunner(Protocol):
    def run(self, query: str, **params: object) -> list[dict[str, object]]: ...


def former_references(
    symbol: Mapping[str, object],
    sources: Iterable[str],
    root: Path = repo.ROOT,
) -> list[str]:
    """Full former references of the exact symbol entry, with graph names as
    the representation of an entry that no owned file states."""
    found: list[str] = []
    owned = False
    raw_src = symbol.get("src")
    extra_src = [str(item) for item in raw_src] if isinstance(raw_src, (list, tuple, set)) else []
    for source in sorted(set(sources) | set(extra_src)):
        path = Path(source)
        if path.parts[:1] != (store.TREE.name,) or path.suffix != ".toml":
            continue
        if not (root / path).is_file():
            continue
        for entry in store.load(root, path).get("symbol", ()):
            address = entry.get("address")
            address = int(address, 16) if isinstance(address, str) else address
            if entry.get("layout") == symbol["layout"] and address == symbol["address"]:
                owned = True
                found.extend(entry.get("former", ()))
    fallback = symbol.get("former")
    fallback_items = [str(item) for item in fallback] if isinstance(fallback, (list, tuple)) else []
    return list(dict.fromkeys(found if owned else fallback_items))


def _stated_profile_keys(graph: _GraphRunner) -> dict[tuple[str, str], dict[str, object]]:
    stated: dict[tuple[str, str], dict[str, object]] = {}
    rows = graph.run(
        "MATCH (f:Kb:Entity {kind: 'feature'})-[t:TARGETS]->(l:Kb:Layout) "
        "RETURN f.slug AS feature, l.key AS layout, properties(t) AS target"
    )
    for row in rows:
        feature = row["feature"]
        if not isinstance(feature, str) or feature not in profiles_adapter.CANONICAL_TABLES:
            continue
        layout_key = str(row["layout"])
        raw_target = row["target"]
        target: dict[str, object] = (
            {str(key): value for key, value in raw_target.items()}
            if isinstance(raw_target, dict)
            else {}
        )
        primary = profiles_adapter.CANONICAL_TABLES[feature]
        tables = [primary, *(["map_families"] if feature == "map_switching" else [])]
        for table in tables:
            key_table = profiles_adapter.KEY_TABLE[table]
            raw_keys = target.get(key_table)
            keys: dict[str, object] = dict(raw_keys) if isinstance(raw_keys, dict) else {}
            if key_table == "symbols":
                raw_roles = target.get("roles")
                if isinstance(raw_roles, dict):
                    keys.update(
                        (str(key), role.get("symbol"))
                        for key, role in raw_roles.items()
                        if isinstance(role, dict)
                    )
            stated[(layout_key, table)] = keys
    return stated


def _keys(
    graph: _GraphRunner,
    meaning: str,
    layout: str | None,
    root: Path,
) -> dict[tuple[str, str, str], str]:
    """The profile keys of the meaning on the images of each layout. A key of a
    canonical table names one role on every layout, so the canonical target
    gives its meaning also where the target of a layout states no such key, as
    a planned target does; a key that the target of a layout states takes its
    meaning from that target."""
    layouts = repo.layouts(root)
    stated = _stated_profile_keys(graph)
    found: dict[tuple[str, str, str], str] = {}
    for on, entry in layouts.items():
        if layout is not None and on != layout:
            continue
        tables = sorted(
            {table for owner, table in stated if owner in (profiles_adapter.CANONICAL, on)}
        )
        for table in tables:
            keys: dict[str, object] = dict(stated.get((profiles_adapter.CANONICAL, table), {}))
            keys.update(
                (key, ref)
                for key, ref in stated.get((on, table), {}).items()
                if isinstance(ref, str)
            )
            for key, ref in keys.items():
                if isinstance(ref, str) and "/".join(ref.split("/")[:2]) == meaning:
                    for image in entry.images:
                        found[(image, table, key)] = on
    return found


def _address(
    profiles: Mapping[str, object],
    image: str,
    table: str,
    key: str,
    seen: tuple[str, ...] = (),
) -> int | None:
    if image in seen:
        raise KbError(f"historical profile inheritance cycle at {image}", code=3)
    raw_profile = profiles.get(image)
    profile = raw_profile if isinstance(raw_profile, dict) else {}
    raw_table = profile.get(table)
    value = raw_table.get(key) if isinstance(raw_table, dict) else None
    inherits = profile.get("inherits")
    if value is None and isinstance(inherits, str) and inherits:
        return _address(profiles, inherits, table, key, (*seen, image))
    if value is None:
        return None
    parsed: object = int(value, 16) if isinstance(value, str) else value
    if isinstance(parsed, bool) or not isinstance(parsed, int) or not 0 <= parsed <= 0xFFFFFFFF:
        raise KbError(
            f"historical profile {image}.{table}.{key}: invalid address {parsed!r}", code=3
        )
    return parsed


def _snapshots(patch: str, commit: str) -> tuple[dict[str, object], dict[str, object]]:
    """Both complete file versions in a diff with whole-file context."""
    before: list[str] = []
    after: list[str] = []
    hunk = False
    for line in patch.splitlines():
        if line.startswith("@@ "):
            hunk = True
            continue
        if not hunk or not line:
            continue
        if line[0] in " -":
            before.append(line[1:])
        if line[0] in " +":
            after.append(line[1:])
    try:
        before_doc = tomllib.loads("\n".join(before)).get("profile", {})
        after_doc = tomllib.loads("\n".join(after)).get("profile", {})
    except tomllib.TOMLDecodeError as error:
        raise KbError(
            f"profile history at {commit}: unreadable snapshot: {error}", code=3
        ) from error
    return (
        {str(key): value for key, value in before_doc.items()}
        if isinstance(before_doc, dict)
        else {},
        {str(key): value for key, value in after_doc.items()}
        if isinstance(after_doc, dict)
        else {},
    )


def _git_profile_log(root: Path, names: list[str], source_path: str) -> str:
    git_bin = shutil.which("git")
    if git_bin is None:
        raise KbError("cannot read profile Git history: git executable not found", code=2)
    pattern = "^[[:space:]]*(" + "|".join(re.escape(name) for name in names) + ")[[:space:]]*="
    command = [
        git_bin,
        "--no-pager",
        "log",
        "--first-parent",
        "--reverse",
        "--diff-merges=first-parent",
        "--format=%x1e%H",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "-p",
        "--unified=100000",
        "-G",
        pattern,
        "--",
        source_path,
    ]
    try:
        result = subprocess.run(  # noqa: S603
            command, cwd=root, capture_output=True, text=True, encoding="utf-8", check=False
        )
    except OSError as error:
        raise KbError(f"cannot read profile Git history: {error}", code=2) from error
    if result.returncode:
        raise KbError(f"cannot read profile Git history: {result.stderr.strip()}", code=2)
    return result.stdout


def profile_changes(
    graph: _GraphRunner,
    meaning: str,
    layout: str | None = None,
    root: Path = repo.ROOT,
) -> list[dict[str, str]]:
    """Address corrections of keys that current feature targets give a meaning.
    Numeric and canonical hexadecimal representations denote one address."""
    keys = _keys(graph, meaning, layout, root)
    if not keys:
        return []
    source_path = profiles_adapter.PROFILES.as_posix()
    stdout = _git_profile_log(root, sorted({key for _, _, key in keys}), source_path)
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str, int, int]] = set()
    for chunk in stdout.split("\x1e")[1:]:
        commit, _, patch = chunk.partition("\n")
        commit = commit.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise KbError(f"profile history: invalid commit {commit!r}", code=3)
        before, after = _snapshots(patch, commit)
        for (image, table, key), on in sorted(keys.items()):
            old = _address(before, image, table, key)
            new = _address(after, image, table, key)
            if old is None or new is None or old == new:
                continue
            identity = (commit, on, table, key, old, new)
            if identity not in seen:
                seen.add(identity)
                found.append(
                    {
                        "commit": commit,
                        "source": source_path,
                        "profile": image,
                        "layout": on,
                        "table": table,
                        "key": key,
                        "old": f"{old:08x}",
                        "new": f"{new:08x}",
                    }
                )
    return found
