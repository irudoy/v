"""Isolated fingerprint-checked read transactions for project consumers."""

from contextlib import ExitStack, contextmanager
import sys

from kb import fingerprint, graph, lock, repo


class ReadTransaction:
    """The established driver result API with mutation clauses refused."""

    def __init__(self, transaction, write_procedures, uri=None):
        self._transaction = transaction
        self._write_procedures = write_procedures
        self.uri = uri

    def run(self, query, parameters=None, **values):
        reason = graph.refusal(query, self._write_procedures)
        if reason:
            raise repo.KbError(reason, code=2)
        params = dict(parameters or {})
        params.update(values)
        from neo4j.exceptions import Neo4jError

        try:
            return self._transaction.run(query, params)
        except Neo4jError as error:
            raise repo.KbError(f"cypher: {error.message}", code=2) from None


class ReadGraph:
    """The compiler Graph result interface over one isolated transaction."""

    def __init__(self, transaction):
        self.transaction = transaction
        self.uri = transaction.uri

    def run(self, query, **params):
        return [record.data() for record in self.transaction.run(query, params)]


@contextmanager
def _open_read(root, source):
    from neo4j.exceptions import Neo4jError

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
            if graph.stale(original, fingerprint.compute(root)):
                raise repo.KbError(
                    "the source fingerprint changes during the isolated read", code=6
                )
        except Neo4jError as error:
            # Result consumption can report a server error after run().
            raise repo.KbError(f"cypher: {error.message}", code=2) from None
        finally:
            transaction.rollback()


@contextmanager
def session(root=repo.ROOT, no_sync=False, held=False):
    """Hold a shared read lock (upgrading cleanly via DCL on stale graph), check
    the source fingerprint, and always roll back the read transaction."""
    log = lambda text: print(text, file=sys.stderr)
    if held or lock.holds_exclusive(root):
        with graph.fresh(root, no_sync=no_sync, held=True, log=log) as source:
            with _open_read(root, source) as view:
                yield view
        return

    stale_error = None
    for _ in range(3):
        with lock.held(root, shared=True):
            with ExitStack() as stack:
                try:
                    source = stack.enter_context(
                        graph.fresh(root, no_sync=True, held=True, log=log)
                    )
                except repo.KbError as error:
                    if no_sync or error.code != 6 or "the graph is stale" not in str(error):
                        raise
                    stale_error = error
                else:
                    view = stack.enter_context(_open_read(root, source))
                    yield view
                    return
        # LOCK_SH is released before checking/upgrading to LOCK_EX so concurrent
        # stale readers never deadlock and wait together on an active sync.
        if lock.active_sync(root):
            continue
        with lock.held(root, shared=False):
            with graph.fresh(root, no_sync=False, held=True, log=log):
                pass
    raise stale_error or repo.KbError("the graph remained stale across read retries", code=6)


@contextmanager
def graph_session(root=repo.ROOT, no_sync=False, held=False):
    """Expose materialized graph rows while retaining the same read boundary."""
    with session(root, no_sync, held=held) as transaction:
        yield ReadGraph(transaction)
