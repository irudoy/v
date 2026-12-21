"""Read-only Cypher guard and query execution for `kb.graph`."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, cast

from neo4j.exceptions import Neo4jError

from kb import repo

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from typing import LiteralString

    from neo4j import Record

    from kb.graph import Graph

# Clauses and commands that change a graph; `kb cypher` refuses them.
WRITES = re.compile(
    r"(?<![.$:\w])(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|FOREACH|LOAD\s+\w+|"
    r"FREE\s+MEMORY|STORAGE\s+MODE|ANALYZE\s+GRAPH|(?:UN)?LOCK\s+DATA|GRANT|REVOKE|DENY|"
    r"BEGIN|COMMIT|ROLLBACK)\b(?!\s*:)",
    re.IGNORECASE,
)
CYPHER_TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*.*?\*/)|"
    r"(?P<literal>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")|"
    r"(?P<quoted>`(?:``|[^`])*`)|(?P<word>[^\W\d]\w*)|(?P<punct>[^\s])",
    re.DOTALL,
)
EXPRESSION_START = frozenset(
    {
        "RETURN",
        "WITH",
        "YIELD",
        "WHERE",
        "BY",
        "DISTINCT",
        "AND",
        "OR",
        "NOT",
        "IN",
        "WHEN",
        "THEN",
        "ELSE",
        "(",
        "[",
        ",",
        "=",
        "+",
        "-",
        "*",
        "/",
        "<",
        ">",
        "|",
    }
)


def _query_tokens(query: str) -> list[re.Match[str]]:
    """Tokens retain identifier positions without interpreting literal data."""
    return [token for token in CYPHER_TOKEN.finditer(query) if token.lastgroup != "comment"]


def _identifier_positions(tokens: list[re.Match[str]]) -> set[int]:
    """Explicit names and references to bound names, rather than clauses."""
    identifiers: set[int] = set()
    bound: set[str] = set()
    yielding = False
    for index, token in enumerate(tokens):
        kind, word = token.lastgroup, token.group()
        if kind not in {"word", "quoted"}:
            continue
        previous = tokens[index - 1].group().upper() if index else ""
        following = tokens[index + 1].group() if index + 1 < len(tokens) else ""
        name = word.casefold()
        declaration = (previous in {"AS", "YIELD"} and index - 1 not in identifiers) or (
            yielding and previous == ","
        )
        procedure = previous == "CALL" and index - 1 not in identifiers
        pattern = previous in {"(", "["} and following in {":", ")", "]", "{"}
        if declaration or pattern:
            bound.add(name)
        if (
            kind == "quoted"
            or previous in {".", ":", "$"}
            or following == ":"
            or declaration
            or pattern
            or procedure
            or (name in bound and previous in EXPRESSION_START)
        ):
            identifiers.add(index)
        if index not in identifiers:
            if word.upper() == "YIELD":
                yielding = True
            elif word.upper() in {
                "RETURN",
                "WITH",
                "WHERE",
                "MATCH",
                "UNWIND",
                "CALL",
                "ORDER",
                "SKIP",
                "LIMIT",
            }:
                yielding = False
    return identifiers


def _call_refusal(
    tokens: list[re.Match[str]],
    identifiers: set[int],
    writers: set[str],
) -> str | None:
    for index, token in enumerate(tokens):
        if token.lastgroup != "word" or token.group().upper() != "CALL" or index in identifiers:
            continue
        parts: list[str] = []
        cursor = index + 1
        while cursor < len(tokens) and tokens[cursor].lastgroup in {"word", "quoted"}:
            part = tokens[cursor].group()
            parts.append(
                part[1:-1].replace("``", "`") if tokens[cursor].lastgroup == "quoted" else part
            )
            cursor += 1
            if cursor >= len(tokens) or tokens[cursor].group() != ".":
                break
            cursor += 1
        if not parts:
            continue
        name = ".".join(parts)
        if name.casefold().startswith("periodic."):
            return f"the procedure {name} executes nested queries; kb cypher is read-only"
        if name.casefold() in writers:
            return f"the procedure {name} writes; kb cypher is read-only"
    return None


def refusal(query: str, write_procedures: Iterable[str] = ()) -> str | None:
    """Why `kb cypher` refuses a query, or None for a read-only one."""
    tokens = _query_tokens(query)
    for token in tokens:
        if token.lastgroup == "punct" and (
            token.group() in {"'", '"', "`"} or query.startswith("/*", token.start())
        ):
            return "cypher: unterminated quote or comment; the query is not executed"
    identifiers = _identifier_positions(tokens)
    chars = list(query)
    for index, token in enumerate(tokens):
        if token.lastgroup == "literal" or index in identifiers:
            chars[token.start() : token.end()] = " " * (token.end() - token.start())
    for token in CYPHER_TOKEN.finditer(query):
        if token.lastgroup == "comment":
            chars[token.start() : token.end()] = " " * (token.end() - token.start())
    found = WRITES.search("".join(chars))
    if found:
        clause = " ".join(found.group(1).split()).upper()
        return f"the query writes ({clause}); kb cypher is read-only"
    writers = {name.casefold() for name in write_procedures}
    return _call_refusal(tokens, identifiers, writers)


def read_query(
    graph: Graph,
    query: str,
    params: Mapping[str, object] | None = None,
) -> tuple[list[str], list[Record]]:
    """(keys, records) of a read-only query, run in a transaction that is
    rolled back."""
    writers = {
        str(row["name"])
        for row in graph.run("CALL mg.procedures() YIELD name, is_write WHERE is_write RETURN name")
    }
    reason = refusal(query, writers)
    if reason is not None:
        raise repo.KbError(reason, code=2)
    with graph.driver.session() as session:
        transaction = session.begin_transaction()
        try:
            result = transaction.run(
                cast("LiteralString", query), dict(params) if params is not None else {}
            )
            keys = list(result.keys())
            records = list(result)
        except Neo4jError as error:
            raise repo.KbError(f"cypher: {error.message}", code=2) from None
        finally:
            transaction.rollback()
    return keys, records
