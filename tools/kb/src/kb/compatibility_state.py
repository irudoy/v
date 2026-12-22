"""Exact-input completion records for coupled compatibility projections."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import kb
from kb import repo

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping

    LogFn = Callable[..., object]
    InputFiles = (
        list[tuple[str, Path]] | list[tuple[str, str | Path]] | tuple[tuple[str, str | Path], ...]
    )
    InputFilesSource = InputFiles | Callable[[], InputFiles]
    InputValuesSource = object

LABEL = "CompatibilityState"
VERSION = 3


class _GraphRunner(Protocol):
    def run(self, query: str, **params: object) -> list[dict[str, object]]: ...


def progress(log: LogFn, text: str) -> None:
    if log is print:
        log(text, flush=True)
    else:
        log(text)


@dataclass(frozen=True)
class Captured:
    """Immutable file bytes and serialized arguments actually used by a group."""

    files: tuple[tuple[str, bytes | None], ...]
    arguments: str

    def digest(self) -> str:
        from kb import compile as kb_compile  # noqa: PLC0415

        payload = {
            "version": VERSION,
            "compiler": kb.__version__,
            "schema": kb_compile.SCHEMA,
            "python": list(sys.version_info[:3]),
            "files": {
                name: hashlib.sha256(data).hexdigest() if data is not None else None
                for name, data in self.files
            },
            "values": json.loads(self.arguments),
        }
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @contextmanager
    def tree(
        self, root: Path, destinations: Mapping[str, str | Path]
    ) -> Generator[Path, None, None]:
        """Private byte copies, without links to mutable inputs or temporary path keys."""
        cache = root / repo.STATE / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="compatibility-inputs-", dir=cache) as temporary:
            directory = Path(temporary)
            written: dict[Path, bytes] = {}
            for name, data in self.files:
                if name not in destinations or data is None:
                    continue
                relative = Path(destinations[name])
                if relative.is_absolute() or ".." in relative.parts or relative == Path():
                    raise repo.KbError(
                        f"invalid captured input destination {name}: {relative}", code=6
                    )
                if relative in written:
                    if written[relative] != data:
                        raise repo.KbError(
                            f"conflicting captured input destination {relative}", code=6
                        )
                    continue
                written[relative] = data
                path = directory / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(0o444)
            yield directory


@dataclass(frozen=True)
class Inputs:
    """Current physical readers and logical loader arguments, captured once per attempt."""

    files: InputFilesSource
    values: InputValuesSource
    required: tuple[str, ...] = ()

    def capture(self) -> Captured:
        files = self.files if isinstance(self.files, list | tuple) else self.files()
        values = self.values() if callable(self.values) else self.values
        found: dict[str, bytes | None] = {}
        for name, path in files:
            if name in found:
                raise repo.KbError(f"duplicate compatibility input {name}", code=6)
            try:
                found[name] = Path(path).read_bytes()
            except FileNotFoundError as error:
                if name in self.required:
                    raise repo.KbError(f"missing compatibility input {name}", code=6) from error
                found[name] = None
        arguments = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return Captured(tuple(found.items()), arguments)

    def digest(self) -> str:
        return self.capture().digest()


class Completed:
    """Writer-owned evidence of complete projection, independent of Meta."""

    def __init__(self, graph: _GraphRunner, log: LogFn = print) -> None:
        self.graph = graph
        self.log = log
        rows = graph.run(
            f"MATCH (s:Kb:{LABEL}) RETURN s.key AS key, "
            "s.digest AS digest, s.version AS version, s.kind AS kind, s.rom AS rom"
        )
        self.records: dict[str, dict[str, object]] = {}
        for row in rows:
            key = row.get("key")
            if not isinstance(key, str):
                raise repo.KbError(f"invalid compatibility completion key {key!r}", code=6)
            if key in self.records:
                raise repo.KbError(f"duplicate compatibility completion {key}", code=6)
            self.records[key] = row

    def invalidate(self, key: str) -> None:
        self.graph.run(f"MATCH (s:Kb:{LABEL} {{key:$key}}) DETACH DELETE s", key=key)
        self.records.pop(key, None)

    def roms(self) -> list[str]:
        return [key for key, row in self.records.items() if row.get("kind") == "rom"]

    def run(  # noqa: PLR0913
        self,
        key: str,
        inputs: Inputs,
        build: Callable[[Captured], object],
        *,
        kind: str,
        rom: str | None = None,
        invalidates: Iterable[str] = (),
    ) -> bool:
        captured = inputs.capture()
        expected = captured.digest()
        previous = self.records.get(key, {})
        if (
            previous.get("version") == VERSION
            and previous.get("digest") == expected
            and previous.get("kind") == kind
            and previous.get("rom") == rom
        ):
            progress(self.log, f"graph group: {key} current ({expected[:16]})")
            return False
        for dependent in invalidates:
            self.invalidate(dependent)
        self.invalidate(key)
        progress(self.log, f"graph group: {key} loading ({expected[:16]})")
        build(captured)
        if inputs.digest() != expected:
            raise repo.KbError(
                f"compatibility inputs change while building {key}; completion and Meta are absent",
                code=6,
            )
        props: dict[str, object] = {
            "key": key,
            "digest": expected,
            "version": VERSION,
            "kind": kind,
            "producer": "derived",
            "src": "compiler",
        }
        if rom is not None:
            props["rom"] = rom
        self.graph.run(f"MERGE (s:Kb:{LABEL} {{key:$key}}) SET s = $props", key=key, props=props)
        self.records[key] = props
        progress(self.log, f"graph group: {key} complete ({expected[:16]})")
        return True
