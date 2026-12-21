"""Isolated fingerprint-checked read transactions for project consumers."""

from __future__ import annotations

import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from neo4j.exceptions import Neo4jError

from kb import fingerprint, graph, lock, repo

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping


def _log_stderr(text: str) -> None:
    sys.stderr.write(f"{text}\n")


class ReadTransaction:
    """The established driver result API with mutation clauses refused."""

    def __init__(
        self,
        transaction: Any,  # noqa: ANN401
        write_procedures: set[str],
        uri: str | None = None,
    ) -> None:
        self._transaction = transaction
        self._write_procedures = write_procedures
        self.uri = uri

    def run(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        **values: Any,  # noqa: ANN401
    ) -> Any:  # noqa: ANN401
        reason = graph.refusal(query, self._write_procedures)
        if reason is not None and reason:
            raise repo.KbError(reason, code=2)
        params = dict(parameters or {})
        params.update(values)
        try:
            return self._transaction.run(query, params)
        except Neo4jError as error:
            raise repo.KbError(f"cypher: {error.message}", code=2) from None


class ReadGraph:
    """The compiler Graph result interface over one isolated transaction."""

    def __init__(self, transaction: ReadTransaction) -> None:
        self.transaction = transaction
        self.uri = transaction.uri

    def run(self, query: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return [record.data() for record in self.transaction.run(query, params)]


@contextmanager
def _open_read(root: Path | str, source: Any) -> Generator[ReadTransaction, None, None]:  # noqa: ANN401
    original = graph.meta(source)
    writers = {
        row["name"]
        for row in source.run(
            "CALL mg.procedures() YIELD name, is_write WHERE is_write RETURN name"
        )
    }
    with source.driver.session(default_access_mode="READ") as connection:
        transaction = connection.begin_transaction()
        try:
            yield ReadTransaction(transaction, writers, getattr(source, "uri", None))
            if graph.stale(original, fingerprint.compute(Path(root))):
                raise repo.KbError(
                    "the source fingerprint changes during the isolated read", code=6
                )
        except Neo4jError as error:
            # Result consumption can report a server error after run().
            raise repo.KbError(f"cypher: {error.message}", code=2) from None
        finally:
            transaction.rollback()


@contextmanager
def session(
    root: Path | str = repo.ROOT,
    no_sync: bool = False,  # noqa: FBT001, FBT002
    held: bool = False,  # noqa: FBT001, FBT002
) -> Generator[ReadTransaction, None, None]:
    """Hold a shared read lock (upgrading cleanly via DCL on stale graph), check
    the source fingerprint, and always roll back the read transaction."""
    root_path = Path(root)
    if held or lock.holds_exclusive(root_path):
        with (
            graph.fresh(root_path, no_sync=no_sync, held=True, log=_log_stderr) as source,
            _open_read(root_path, source) as view,
        ):
            yield view
        return

    stale_error: repo.KbError | None = None
    for _ in range(3):
        with lock.held(root_path, shared=True), ExitStack() as stack:
            try:
                source = stack.enter_context(
                    graph.fresh(root_path, no_sync=True, held=True, log=_log_stderr)
                )
            except repo.KbError as error:
                if no_sync or error.code != 6 or "the graph is stale" not in str(error):
                    raise
                stale_error = error
            else:
                view = stack.enter_context(_open_read(root_path, source))
                yield view
                return
        # LOCK_SH is released before checking/upgrading to LOCK_EX so concurrent
        # stale readers never deadlock and wait together on an active sync.
        if lock.active_sync(root_path):
            continue
        with (
            lock.held(root_path, shared=False),
            graph.fresh(root_path, no_sync=False, held=True, log=_log_stderr),
        ):
            pass
    raise stale_error or repo.KbError("the graph remained stale across read retries", code=6)


@contextmanager
def graph_session(
    root: Path | str = repo.ROOT,
    no_sync: bool = False,  # noqa: FBT001, FBT002
    held: bool = False,  # noqa: FBT001, FBT002
) -> Generator[ReadGraph, None, None]:
    """Expose materialized graph rows while retaining the same read boundary."""
    with session(root, no_sync, held=held) as transaction:
        yield ReadGraph(transaction)
